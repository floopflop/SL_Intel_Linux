/* sl7_speaker: the Surface Laptop 7 (Intel) speaker processing as a LADSPA plugin.
 *
 * Windows runs Microsoft's "Surface APO" on the built-in speakers. Its tuning for each model is a JSON
 * file in the Surface driver pack (SurfaceAPO_<subsystem>.json); gen-tuning.py turns that file into
 * tuning.h, and this plugin runs the same chain with those numbers:
 *
 *   volume -> correction EQ -> volume-dependent low shelf, 60 Hz notch, high shelf
 *          -> 4-band compressor -> narrow-band limiters -> look-ahead output limiter
 *
 * The volume comes first on purpose: as the listening level drops, the shelves lift the bass and the
 * treble back up, and the compressor and limiters only start working near full volume. That is why the
 * plugin has "Volume L" and "Volume R" controls instead of leaving the volume to the sink (PipeWire's
 * filter-chain maps the sink's channel volumes onto them with capture.volumes). The tables follow the
 * louder of the two, so the balance slider still works.
 *
 * What is Microsoft's: every number in tuning.h. What is ours: the realisation. The crossover is
 * Linkwitz-Riley 4th order with all-pass alignment (the JSON gives only the frequencies), detectors are
 * peak followers with hold and exponential release, set changes are interpolated instead of switched.
 *
 * "Output gain" exists for safety, not for loudness. The real speaker sink behind the plugin is kept at
 * a low fixed volume and the plugin multiplies its output by the inverse, in floating point, so the two
 * cancel exactly. If the plugin is ever missing, whatever reaches the speaker sink directly is quiet
 * instead of unprocessed at full level.
 *
 * Build: gcc -O2 -fPIC -shared -I<dir with tuning.h> -o sl7_speaker.so sl7_speaker.c -lm
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <xmmintrin.h>

#include "ladspa_abi.h"
#include "tuning.h"

enum {
	P_IN_L, P_IN_R, P_OUT_L, P_OUT_R,
	P_VOL_L, P_VOL_R, /* linear gain 0..1, the sink's channel volumes */
	P_ENABLE,        /* 0 = volume only (for A/B), 1 = process */
	P_TRIM,          /* dB of fixed attenuation after the plugin (DSP volume); shifts the volume tables */
	P_DSP_HP,        /* 1 = a high-pass already sits after the plugin (SOF DSP), skip Microsoft's */
	P_BASS_LIMIT,    /* deepest volume step (dB below full) the low shelf and notch follow */
	P_TREBLE_LIMIT,  /* same for the high shelf */
	P_STAGES,        /* bit mask of the stages below, 31 = all */
	P_OUT_GAIN,      /* dB added at the very end, undoing a fixed attenuation of the sink behind the plugin */
	P_TAPER,         /* the volume slider's curve: gain = position ^ taper. 3 = PipeWire's own, 1.75 = Windows' */
	P_LATENCY,       /* out: delay in samples */
	P_COUNT
};
#define ST_EQ      1
#define ST_VOLDEP  2
#define ST_DRC     4
#define ST_CRYSTAL 8
#define ST_LIMIT   16

#define TICK 16          /* samples per control update */
#define SUB_HP_HZ 35.0   /* our own high-pass when the DSP already applies its 100 Hz one */
#define DSP_HP_HZ 100.0  /* that one: 2nd-order Butterworth (SOF's highpass_100hz_0db_48khz) */
#define NBANDS 4
#define NCR (TUN_CRYSTAL_N > 0 ? TUN_CRYSTAL_N : 1)

typedef struct { double b0, b1, b2, a1, a2; } coef_t;
typedef struct { double z1, z2; } state_t;

/* transposed direct form II: tolerates coefficients that move */
static inline double bq(const coef_t *c, state_t *s, double x)
{
	double y = c->b0 * x + s->z1;
	s->z1 = c->b1 * x - c->a1 * y + s->z2;
	s->z2 = c->b2 * x - c->a2 * y;
	return y;
}

/* The ceiling behind a high-pass.
 *
 * The sound card's DSP filters what leaves the plugin (its 100 Hz high-pass comes after us), and a
 * high-pass behind a ceiling lets peaks grow again: the flat top that the ceiling made sags towards
 * zero in the filter, and the next edge starts from there. A full-scale 100 Hz square wave leaves
 * that filter 7.2 dB above the ceiling. The stock path had its compressor behind the filter and
 * never put more than -4.1 dBFS on the amplifier, which runs without its protection firmware here.
 *
 * So the plugin runs a copy of that filter on its own output and keeps the copy's output under
 * the ceiling too: where a sample would take it over, the sample is moved just far enough that it
 * does not. For anything but hard-clipped bass this never happens and the signal passes untouched.
 * x is at most `ceil` in magnitude on entry and on return. */
static inline double hp_guard(const coef_t *c, state_t *s, double x, double ceil)
{
	double y = c->b0 * x + s->z1;
	if (y > ceil || y < -ceil) {
		y = y > 0 ? ceil : -ceil;
		x = (y - s->z1) / c->b0;
		if (x > ceil) x = ceil; else if (x < -ceil) x = -ceil;
		y = c->b0 * x + s->z1;
	}
	s->z1 = c->b1 * x - c->a1 * y + s->z2;
	s->z2 = c->b2 * x - c->a2 * y;
	return x;
}

static coef_t from5(const double *v)
{
	coef_t c = { v[0], v[1], v[2], v[3], v[4] };
	return c;
}

enum { F_LP, F_HP, F_BP, F_AP };
static coef_t design(int type, double f, double q, double fs)
{
	double w = 2.0 * M_PI * f / fs, cw = cos(w), al = sin(w) / (2.0 * q), a0 = 1.0 + al;
	coef_t c = { 0 };
	switch (type) {
	case F_LP: c.b0 = (1 - cw) / 2; c.b1 = 1 - cw; c.b2 = c.b0; break;
	case F_HP: c.b0 = (1 + cw) / 2; c.b1 = -(1 + cw); c.b2 = c.b0; break;
	case F_BP: c.b0 = al; c.b1 = 0; c.b2 = -al; break;            /* 0 dB at the centre */
	case F_AP: c.b0 = 1 - al; c.b1 = -2 * cw; c.b2 = 1 + al; break;
	}
	c.b0 /= a0; c.b1 /= a0; c.b2 /= a0;
	c.a1 = -2 * cw / a0; c.a2 = (1 - al) / a0;
	return c;
}

/* Level detector and gain smoother shared by the compressor bands and the narrow-band limiters.
 * The envelope jumps to a new peak, holds, then decays; the gain follows the envelope on the way up
 * (release) and approaches it with the attack time on the way down. */
typedef struct {
	double pk;           /* peak seen since the last tick */
	double env;
	int hold, hold_len;
	double rel;          /* envelope decay per tick */
	double att;          /* share of the remaining gain change taken per tick */
	double g_db;         /* gain in dB, <= 0 */
	double g, g_step;    /* linear gain, ramped per sample */
} dyn_t;

static void dyn_init(dyn_t *d, double attack_ms, double hold_ms, double release_ms, double fs)
{
	double tick_s = TICK / fs;
	memset(d, 0, sizeof(*d));
	d->hold_len = (int)(hold_ms * 1e-3 / tick_s + 0.5);
	d->rel = exp(-tick_s / (release_ms > 0.1 ? release_ms * 1e-3 : 1e-4));
	d->att = 1.0 - exp(-tick_s / (attack_ms > 0.1 ? attack_ms * 1e-3 : 1e-4));
	d->g = 1.0;
}

static inline double dyn_env(dyn_t *d)
{
	if (d->pk >= d->env) { d->env = d->pk; d->hold = d->hold_len; }
	else if (d->hold > 0) d->hold--;
	else { d->env *= d->rel; if (d->env < d->pk) d->env = d->pk; }
	d->pk = 0;
	return d->env;
}

static inline void dyn_gain(dyn_t *d, double target_db)
{
	if (target_db < d->g_db) d->g_db += (target_db - d->g_db) * d->att;
	else d->g_db = target_db;
	d->g_step = (exp(d->g_db * (M_LN10 / 20.0)) - d->g) / TICK;
}

typedef struct {
	LADSPA_Data *port[P_COUNT];
	double fs;
	int ok;                       /* the sample rate matches the tuning */
	unsigned tick_pos;

	double vol[2], vol_c;         /* smoothed channel volumes and their per-sample coefficient */
	double en, en_c;              /* smoothed enable */

	coef_t c_static[2][TUN_STATIC_N > 0 ? TUN_STATIC_N : 1];
	coef_t c_hp[2][TUN_HP_N > 0 ? TUN_HP_N : 1];
	state_t s_static[2][TUN_STATIC_N > 0 ? TUN_STATIC_N : 1];
	state_t s_hp[2][TUN_HP_N > 0 ? TUN_HP_N : 1];
	coef_t c_sub;
	state_t s_sub[2];
	coef_t c_dsp;            /* a copy of the DSP's high-pass, to know what it makes of our output */
	state_t s_dsp[2];

	coef_t c_ls[TUN_LS_STAGES][2], c_pn[TUN_PN_STAGES][2], c_hs[TUN_HS_STAGES][2];
	state_t s_ls[TUN_LS_STAGES][2], s_pn[TUN_PN_STAGES][2], s_hs[TUN_HS_STAGES][2];

	coef_t x_lp[3], x_hp[3], x_ap[3];
	state_t xs[2][14];
	double pre[NBANDS], pre_step[NBANDS];
	double thr[NBANDS], ratio[NBANDS], blimit[NBANDS];
	dyn_t band[NBANDS];

	coef_t c_cr[NCR];
	state_t s_cr[2][NCR];
	dyn_t cr[NCR];

	/* output limiter: delay line, sliding minimum of the gain each sample needs, smoothed gain */
	unsigned D, W, dpos;
	float *dl[2], *dry[2];
	double *dq_val;
	uint64_t *dq_idx;
	unsigned dq_head, dq_len, dq_cap;
	uint64_t n;
	double lg, l_att, l_rel, ceil;
} sl7_t;

/* position of volume `v` (dB) in a descending anchor table: set index and blend toward the next set */
static inline void locate(const double *anchor, int sets, double v, int *k, double *f)
{
	int i;
	*k = 0; *f = 0;
	if (sets < 2 || v >= anchor[0]) return;
	if (v <= anchor[sets - 1]) { *k = sets - 1; return; }
	for (i = 0; i < sets - 1; i++)
		if (v > anchor[i + 1]) break;
	*k = i;
	*f = (anchor[i] - v) / (anchor[i] - anchor[i + 1]);
}

/* tab is [sets][stages][2][5]; blend two neighbouring sets. Both are stable and the stable region of
 * (a1, a2) is convex, so every blend is stable too. */
static void blend(coef_t *out, const double *tab, const double *anchor, int sets, int stages, double v)
{
	int k, s, c;
	double f;
	locate(anchor, sets, v, &k, &f);
	for (s = 0; s < stages; s++)
		for (c = 0; c < 2; c++) {
			const double *a = tab + ((k * stages + s) * 2 + c) * 5;
			const double *b = f > 0 ? tab + (((k + 1) * stages + s) * 2 + c) * 5 : a;
			coef_t *o = &out[s * 2 + c];
			o->b0 = a[0] + f * (b[0] - a[0]);
			o->b1 = a[1] + f * (b[1] - a[1]);
			o->b2 = a[2] + f * (b[2] - a[2]);
			o->a1 = a[3] + f * (b[3] - a[3]);
			o->a2 = a[4] + f * (b[4] - a[4]);
		}
}

static inline double ctl(const sl7_t *p, int i, double lo, double hi, double dflt)
{
	double v = p->port[i] ? *p->port[i] : dflt;
	if (!(v >= lo)) v = lo;      /* also catches NaN */
	if (v > hi) v = hi;
	return v;
}

/* once per TICK samples: follow the volume through the tables, update detectors and gain ramps */
static void tick(sl7_t *p)
{
	double vmax = p->vol[0] > p->vol[1] ? p->vol[0] : p->vol[1];
	double v = 20.0 * log10(vmax > 1e-6 ? vmax : 1e-6) + ctl(p, P_TRIM, -40, 0, 0);
	double vb = -ctl(p, P_BASS_LIMIT, 0, 60, 60), vt = -ctl(p, P_TREBLE_LIMIT, 0, 60, 60);
	int j, k;
	double f;

	blend(&p->c_ls[0][0], &tun_ls[0][0][0][0], tun_ls_anchor, TUN_LS_SETS, TUN_LS_STAGES, v > vb ? v : vb);
	blend(&p->c_pn[0][0], &tun_pn[0][0][0][0], tun_pn_anchor, TUN_PN_SETS, TUN_PN_STAGES, v > vb ? v : vb);
	blend(&p->c_hs[0][0], &tun_hs[0][0][0][0], tun_hs_anchor, TUN_HS_SETS, TUN_HS_STAGES, v > vt ? v : vt);

	locate(tun_drc_anchor, TUN_DRC_SETS, v, &k, &f);
	for (j = 0; j < NBANDS; j++) {
		int k2 = f > 0 ? k + 1 : k;
		double pre_db = tun_drc_pre[k][j] + f * (tun_drc_pre[k2][j] - tun_drc_pre[k][j]);
		double env, in_db, out_db;
		p->thr[j] = tun_drc_thr[k][j] + f * (tun_drc_thr[k2][j] - tun_drc_thr[k][j]);
		p->ratio[j] = tun_drc_ratio[k][j] + f * (tun_drc_ratio[k2][j] - tun_drc_ratio[k][j]);
		p->blimit[j] = tun_drc_limit[k][j] + f * (tun_drc_limit[k2][j] - tun_drc_limit[k][j]);
		p->pre_step[j] = (exp(pre_db * (M_LN10 / 20.0)) - p->pre[j]) / TICK;

		env = dyn_env(&p->band[j]);
		in_db = 20.0 * log10(env + 1e-10);
		out_db = in_db;
		if (in_db > p->thr[j] && p->ratio[j] > 1.0) out_db = p->thr[j] + (in_db - p->thr[j]) / p->ratio[j];
		if (out_db > p->blimit[j]) out_db = p->blimit[j];
		dyn_gain(&p->band[j], out_db - in_db);
	}
	for (j = 0; j < TUN_CRYSTAL_N; j++) {
		double over = 20.0 * log10(dyn_env(&p->cr[j]) + 1e-10) - tun_cr_limit[j];
		dyn_gain(&p->cr[j], over > 0 ? -over : 0);
	}
}

static inline double limiter(sl7_t *p, double s)
{
	double req = s > p->ceil ? p->ceil / s : 1.0, m;
	while (p->dq_len && p->dq_val[(p->dq_head + p->dq_len - 1) % p->dq_cap] >= req) p->dq_len--;
	p->dq_val[(p->dq_head + p->dq_len) % p->dq_cap] = req;
	p->dq_idx[(p->dq_head + p->dq_len) % p->dq_cap] = p->n;
	p->dq_len++;
	while (p->dq_idx[p->dq_head] + p->W <= p->n) { p->dq_head = (p->dq_head + 1) % p->dq_cap; p->dq_len--; }
	p->n++;
	m = p->dq_val[p->dq_head];
	p->lg += (m - p->lg) * (m < p->lg ? p->l_att : p->l_rel);
	return p->lg;
}

static void run(LADSPA_Handle h, unsigned long count)
{
	sl7_t *p = h;
	const LADSPA_Data *in[2] = { p->port[P_IN_L], p->port[P_IN_R] };
	LADSPA_Data *out[2] = { p->port[P_OUT_L], p->port[P_OUT_R] };
	double vol_t[2] = { ctl(p, P_VOL_L, 0, 1, 0), ctl(p, P_VOL_R, 0, 1, 0) };
	double taper = ctl(p, P_TAPER, 1, 3, 3);
	double en_t = ctl(p, P_ENABLE, 0, 1, 1) >= 0.5 ? 1.0 : 0.0;
	int dsp_hp = ctl(p, P_DSP_HP, 0, 1, 1) >= 0.5;
	int mask = (int)(ctl(p, P_STAGES, 0, 31, 31) + 0.5);
	double og = exp(ctl(p, P_OUT_GAIN, 0, 40, 0) * (M_LN10 / 20.0));
	unsigned csr = _mm_getcsr();
	unsigned long i;
	int c, j;

	if (!in[0] || !in[1] || !out[0] || !out[1]) return;

	/* The sink's volume arrives as PipeWire means it: the cube of the slider's position, which is
	 * -18 dB half way and -36 dB at a quarter. The tuning was made for the slider of Windows, whose
	 * curve is close to position ^ 1.75 (-10.5 dB half way, -20 dB at a quarter, -35 dB at a tenth):
	 * its volume-dependent stages only span the top 25 dB, which is most of that slider and a fifth
	 * of PipeWire's. So the position is taken back out of the volume and raised to the taper. */
	if (taper < 3.0) {
		vol_t[0] = pow(vol_t[0], taper / 3.0);
		vol_t[1] = pow(vol_t[1], taper / 3.0);
	}
	if (p->port[P_LATENCY]) *p->port[P_LATENCY] = (LADSPA_Data)p->D;
	_mm_setcsr(csr | 0x8040);                 /* flush-to-zero, denormals-are-zero */
	if (!p->ok) mask = 0;
	if (!(mask & ST_LIMIT)) p->lg = 1.0;

	for (i = 0; i < count; i++) {
		double x[2], dry[2], g;

		if (p->tick_pos == 0) tick(p);
		p->tick_pos = (p->tick_pos + 1) % TICK;
		p->vol[0] += (vol_t[0] - p->vol[0]) * p->vol_c;
		p->vol[1] += (vol_t[1] - p->vol[1]) * p->vol_c;
		p->en += (en_t - p->en) * p->en_c;

		for (c = 0; c < 2; c++) {
			double s = in[c][i];
			if (!(fabs(s) <= 64.0)) s = 0;    /* NaN, infinity or garbage must not reach the filter states */
			x[c] = s * p->vol[c];
			dry[c] = p->dry[c][p->dpos];
			p->dry[c][p->dpos] = (float)x[c];
		}

		if (mask & ST_EQ)
			for (c = 0; c < 2; c++) {
				double s = x[c];
				for (j = 0; j < TUN_STATIC_N; j++)
					s = bq(&p->c_static[c][j], &p->s_static[c][j], s);
				if (dsp_hp) s = bq(&p->c_sub, &p->s_sub[c], s);
				else for (j = 0; j < TUN_HP_N; j++) s = bq(&p->c_hp[c][j], &p->s_hp[c][j], s);
				x[c] = s;
			}

		if (mask & ST_VOLDEP)
			for (c = 0; c < 2; c++) {
				double s = x[c];
				for (j = 0; j < TUN_LS_STAGES; j++) s = bq(&p->c_ls[j][c], &p->s_ls[j][c], s);
				for (j = 0; j < TUN_PN_STAGES; j++) s = bq(&p->c_pn[j][c], &p->s_pn[j][c], s);
				for (j = 0; j < TUN_HS_STAGES; j++) s = bq(&p->c_hs[j][c], &p->s_hs[j][c], s);
				x[c] = s;
			}

		if ((mask & ST_DRC) && TUN_DRC_ENABLED) {
			double b[2][NBANDS];
			for (c = 0; c < 2; c++) {
				state_t *s = p->xs[c];
				double lo, hi;
				lo = bq(&p->x_lp[1], &s[0], x[c]); lo = bq(&p->x_lp[1], &s[1], lo);
				hi = bq(&p->x_hp[1], &s[2], x[c]); hi = bq(&p->x_hp[1], &s[3], hi);
				lo = bq(&p->x_ap[2], &s[4], lo);     /* what the upper split does to phase */
				hi = bq(&p->x_ap[0], &s[5], hi);     /* what the lower split does to phase */
				b[c][0] = bq(&p->x_lp[0], &s[6], lo); b[c][0] = bq(&p->x_lp[0], &s[7], b[c][0]);
				b[c][1] = bq(&p->x_hp[0], &s[8], lo); b[c][1] = bq(&p->x_hp[0], &s[9], b[c][1]);
				b[c][2] = bq(&p->x_lp[2], &s[10], hi); b[c][2] = bq(&p->x_lp[2], &s[11], b[c][2]);
				b[c][3] = bq(&p->x_hp[2], &s[12], hi); b[c][3] = bq(&p->x_hp[2], &s[13], b[c][3]);
			}
			x[0] = x[1] = 0;
			for (j = 0; j < NBANDS; j++) {
				dyn_t *d = &p->band[j];
				double l, r, a;
				p->pre[j] += p->pre_step[j];
				d->g += d->g_step;
				l = b[0][j] * p->pre[j]; r = b[1][j] * p->pre[j];
				a = fabs(l) > fabs(r) ? fabs(l) : fabs(r);
				if (a > d->pk) d->pk = a;
				x[0] += l * d->g; x[1] += r * d->g;
			}
		}

		if (mask & ST_CRYSTAL)
			for (j = 0; j < TUN_CRYSTAL_N; j++) {
				dyn_t *d = &p->cr[j];
				double l = bq(&p->c_cr[j], &p->s_cr[0][j], x[0]);
				double r = bq(&p->c_cr[j], &p->s_cr[1][j], x[1]);
				double a = fabs(l) > fabs(r) ? fabs(l) : fabs(r);
				if (a > d->pk) d->pk = a;
				d->g += d->g_step;
				x[0] -= (1.0 - d->g) * l;       /* at full reduction this is a notch at F0 */
				x[1] -= (1.0 - d->g) * r;
			}

		g = 1.0;
		if (mask & ST_LIMIT) {
			double a = fabs(x[0]) > fabs(x[1]) ? fabs(x[0]) : fabs(x[1]);
			g = limiter(p, a);
		}
		for (c = 0; c < 2; c++) {
			double wet = p->dl[c][p->dpos] * g, y;
			p->dl[c][p->dpos] = (float)x[c];
			if (!p->ok) wet = dry[c];
			y = dry[c] + p->en * (wet - dry[c]);
			/* nothing leaves above the limit, whatever the stage mask says */
			if (y > p->ceil) y = p->ceil; else if (y < -p->ceil) y = -p->ceil;
			/* nor behind the DSP's high-pass, enabled or not */
			if (dsp_hp) y = hp_guard(&p->c_dsp, &p->s_dsp[c], y, p->ceil);
			out[c][i] = (LADSPA_Data)(y * og);
		}
		p->dpos = (p->dpos + 1) % p->D;
	}
	_mm_setcsr(csr);
}

static void reset(sl7_t *p)
{
	int j, c;
	memset(p->s_static, 0, sizeof(p->s_static)); memset(p->s_hp, 0, sizeof(p->s_hp));
	memset(p->s_sub, 0, sizeof(p->s_sub));
	memset(p->s_dsp, 0, sizeof(p->s_dsp));
	memset(p->s_ls, 0, sizeof(p->s_ls)); memset(p->s_pn, 0, sizeof(p->s_pn)); memset(p->s_hs, 0, sizeof(p->s_hs));
	memset(p->xs, 0, sizeof(p->xs)); memset(p->s_cr, 0, sizeof(p->s_cr));
	for (j = 0; j < NBANDS; j++) {
		dyn_init(&p->band[j], tun_drc_attack_ms[j], tun_drc_hold_ms[j], tun_drc_release_ms[j], p->fs);
		p->pre[j] = 1.0; p->pre_step[j] = 0;
	}
	for (j = 0; j < TUN_CRYSTAL_N; j++)
		dyn_init(&p->cr[j], tun_cr_attack[j], tun_cr_hold[j], tun_cr_release[j], p->fs);
	for (c = 0; c < 2; c++) {
		memset(p->dl[c], 0, p->D * sizeof(float));
		memset(p->dry[c], 0, p->D * sizeof(float));
	}
	p->dpos = 0; p->dq_head = 0; p->dq_len = 0; p->n = 0; p->lg = 1.0;
	p->tick_pos = 0;
	p->vol[0] = p->vol[1] = 0;  /* fade in from silence */
	p->en = 1.0;
}

static LADSPA_Handle instantiate(const LADSPA_Descriptor *d, unsigned long rate)
{
	sl7_t *p = calloc(1, sizeof(*p));
	int j, c;
	double att;
	(void)d;
	if (!p) return NULL;
	p->fs = (double)rate;
	p->ok = rate == TUN_RATE;
	p->vol_c = 1.0 - exp(-1.0 / (TUN_VOL_TRANSITION_MS * 1e-3 / 4.0 * p->fs));   /* settles within the transition time */
	p->en_c = 1.0 - exp(-1.0 / (0.015 * p->fs));
	p->c_sub = design(F_HP, SUB_HP_HZ, M_SQRT1_2, p->fs);
	p->c_dsp = design(F_HP, DSP_HP_HZ, M_SQRT1_2, p->fs);
	for (c = 0; c < 2; c++) {
		for (j = 0; j < TUN_STATIC_N; j++) p->c_static[c][j] = from5(tun_static[c][j]);
		for (j = 0; j < TUN_HP_N; j++) p->c_hp[c][j] = from5(tun_hp[c][j]);
	}
	for (j = 0; j < 3; j++) {
		p->x_lp[j] = design(F_LP, tun_drc_xover[j], M_SQRT1_2, p->fs);
		p->x_hp[j] = design(F_HP, tun_drc_xover[j], M_SQRT1_2, p->fs);
		p->x_ap[j] = design(F_AP, tun_drc_xover[j], M_SQRT1_2, p->fs);
	}
	for (j = 0; j < TUN_CRYSTAL_N; j++)
		p->c_cr[j] = design(F_BP, tun_cr_f0[j], tun_cr_f0[j] / tun_cr_bw[j], p->fs);

	p->ceil = exp(TUN_LIM_LIMIT * (M_LN10 / 20.0));
	p->D = (unsigned)(TUN_LIM_LOOKAHEAD * 1e-3 * p->fs + 0.5);
	if (p->D < 1) p->D = 1;
	p->W = p->D + (unsigned)(TUN_LIM_HOLD * 1e-3 * p->fs + 0.5) + 1;
	p->dq_cap = p->W + 1;
	/* the gain must have arrived when the peak leaves the delay line */
	att = TUN_LIM_ATTACK * 1e-3 < TUN_LIM_LOOKAHEAD * 1e-3 / 7.0 ? TUN_LIM_ATTACK * 1e-3 : TUN_LIM_LOOKAHEAD * 1e-3 / 7.0;
	p->l_att = 1.0 - exp(-1.0 / ((att > 1e-5 ? att : 1e-5) * p->fs));
	p->l_rel = 1.0 - exp(-1.0 / ((TUN_LIM_RELEASE > 0.1 ? TUN_LIM_RELEASE : 0.1) * 1e-3 * p->fs));
	p->dq_val = calloc(p->dq_cap, sizeof(double));
	p->dq_idx = calloc(p->dq_cap, sizeof(uint64_t));
	for (c = 0; c < 2; c++) {
		p->dl[c] = calloc(p->D, sizeof(float));
		p->dry[c] = calloc(p->D, sizeof(float));
	}
	if (!p->dq_val || !p->dq_idx || !p->dl[0] || !p->dl[1] || !p->dry[0] || !p->dry[1]) {
		free(p->dq_val); free(p->dq_idx);
		for (c = 0; c < 2; c++) { free(p->dl[c]); free(p->dry[c]); }
		free(p);
		return NULL;
	}
	reset(p);
	return p;
}

static void connect_port(LADSPA_Handle h, unsigned long port, LADSPA_Data *data)
{
	sl7_t *p = h;
	if (port >= P_COUNT) return;
	p->port[port] = data;
	if (port == P_LATENCY && data) *data = (LADSPA_Data)p->D;    /* hosts read it before the first run */
}

static void activate(LADSPA_Handle h) { reset(h); }

static void cleanup(LADSPA_Handle h)
{
	sl7_t *p = h;
	int c;
	free(p->dq_val); free(p->dq_idx);
	for (c = 0; c < 2; c++) { free(p->dl[c]); free(p->dry[c]); }
	free(p);
}

#define AUDIO_IN  (LADSPA_PORT_INPUT | LADSPA_PORT_AUDIO)
#define AUDIO_OUT (LADSPA_PORT_OUTPUT | LADSPA_PORT_AUDIO)
#define CTL_IN    (LADSPA_PORT_INPUT | LADSPA_PORT_CONTROL)
#define CTL_OUT   (LADSPA_PORT_OUTPUT | LADSPA_PORT_CONTROL)
#define BOUNDED   (LADSPA_HINT_BOUNDED_BELOW | LADSPA_HINT_BOUNDED_ABOVE)

static const LADSPA_PortDescriptor port_desc[P_COUNT] = {
	AUDIO_IN, AUDIO_IN, AUDIO_OUT, AUDIO_OUT, CTL_IN, CTL_IN, CTL_IN, CTL_IN, CTL_IN, CTL_IN, CTL_IN, CTL_IN, CTL_IN,
	CTL_IN, CTL_OUT,
};
static const char *const port_names[P_COUNT] = {
	"In L", "In R", "Out L", "Out R", "Volume L", "Volume R", "Enable", "Trim", "DSP highpass", "Bass limit", "Treble limit",
	"Stages", "Output gain", "Taper", "latency",
};
static const LADSPA_PortRangeHint port_hints[P_COUNT] = {
	{ 0, 0, 0 }, { 0, 0, 0 }, { 0, 0, 0 }, { 0, 0, 0 },
	{ BOUNDED | LADSPA_HINT_DEFAULT_MINIMUM, 0, 1 },                          /* Volume L: silent until told */
	{ BOUNDED | LADSPA_HINT_DEFAULT_MINIMUM, 0, 1 },                          /* Volume R */
	{ LADSPA_HINT_TOGGLED | LADSPA_HINT_DEFAULT_1, 0, 1 },                    /* Enable */
	{ BOUNDED | LADSPA_HINT_DEFAULT_MAXIMUM, -40, 0 },                        /* Trim (dB) */
	{ LADSPA_HINT_TOGGLED | LADSPA_HINT_DEFAULT_1, 0, 1 },                    /* DSP highpass */
	{ BOUNDED | LADSPA_HINT_DEFAULT_MAXIMUM, 0, 60 },                         /* Bass limit (dB) */
	{ BOUNDED | LADSPA_HINT_DEFAULT_MAXIMUM, 0, 60 },                         /* Treble limit (dB) */
	{ BOUNDED | LADSPA_HINT_INTEGER | LADSPA_HINT_DEFAULT_MAXIMUM, 0, 31 },   /* Stages */
	{ BOUNDED | LADSPA_HINT_DEFAULT_MINIMUM, 0, 40 },                         /* Output gain (dB) */
	{ BOUNDED | LADSPA_HINT_DEFAULT_MAXIMUM, 1, 3 },                          /* Taper: PipeWire's curve unless told */
	{ 0, 0, 0 },
};

static const LADSPA_Descriptor descriptor = {
	.UniqueID = 0x534c3753,   /* "SL7S"; not registered, the plugin is loaded by path */
	.Label = "sl7_speaker",
	.Properties = LADSPA_PROPERTY_HARD_RT_CAPABLE,
	.Name = "Surface Laptop 7 speaker processing (" TUN_NAME ")",
	.Maker = "SL_Intel_Linux",
	.Copyright = "GPL-2.0-or-later",
	.PortCount = P_COUNT,
	.PortDescriptors = port_desc,
	.PortNames = port_names,
	.PortRangeHints = port_hints,
	.instantiate = instantiate,
	.connect_port = connect_port,
	.activate = activate,
	.run = run,
	.cleanup = cleanup,
};

__attribute__((visibility("default")))
const LADSPA_Descriptor *ladspa_descriptor(unsigned long index)
{
	return index == 0 ? &descriptor : NULL;
}
