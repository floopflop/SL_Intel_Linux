/* Offline driver for sl7_speaker.c: runs the plugin through its LADSPA entry points on synthetic
 * signals and prints numbers for check.py to judge. No sound device is involved.
 *
 *   harness resp  CH VOL_DB TRIM DSPHP MASK BASSLIM TREBLIM F...   small-signal gain (dB) per frequency
 *   harness tone  CH FREQ IN_DB VOL_DB TRIM DSPHP MASK             steady-state level of a sine (dBFS)
 *   harness stress SECONDS SEED                                    hostile input; peak, finiteness, speed
 *   harness regrow WAVE FREQ IN_DB ENABLE TRIM                     what the DSP's high-pass after the plugin does
 *                                                                  to the peak: WAVE 0 sine, 1 square, 2 sawtooth
 */
#include <stdio.h>
#include <time.h>
#include "../sl7_speaker.c"

#define FS 48000

typedef struct {
	LADSPA_Handle h;
	const LADSPA_Descriptor *d;
	LADSPA_Data ctl[P_COUNT];
} inst_t;

/* the plugin keeps the addresses of t->ctl, so the instance must stay where the caller put it */
static void make(inst_t *t, unsigned long rate)
{
	int i;
	t->d = ladspa_descriptor(0);
	t->h = t->d->instantiate(t->d, rate);
	if (!t->h) { fprintf(stderr, "instantiate failed\n"); exit(2); }
	for (i = 0; i < P_COUNT; i++) { t->ctl[i] = 0; if (i >= P_VOL_L) t->d->connect_port(t->h, i, &t->ctl[i]); }
	t->ctl[P_VOL_L] = t->ctl[P_VOL_R] = 1; t->ctl[P_ENABLE] = 1; t->ctl[P_TRIM] = 0; t->ctl[P_DSP_HP] = 1;
	t->ctl[P_BASS_LIMIT] = 60; t->ctl[P_TREBLE_LIMIT] = 60; t->ctl[P_STAGES] = 31;
	t->ctl[P_OUT_GAIN] = getenv("SL7_OUT_GAIN") ? (float)atof(getenv("SL7_OUT_GAIN")) : 0;
	t->ctl[P_TAPER] = getenv("SL7_TAPER") ? (float)atof(getenv("SL7_TAPER")) : 3;    /* 3: the volume as given */
	t->d->activate(t->h);
}

/* run a stereo sine through the plugin, return amplitude of that frequency in channel ch over the last second */
static double sine(inst_t *t, int ch, double f, double amp, double settle_s, double *peak)
{
	static float in[2][256], out[2][256];
	double w = 2 * M_PI * f / FS, re = 0, im = 0, pk = 0;
	long n = 0, total = (long)((settle_s + 1.0) * FS), start = (long)(settle_s * FS), i, cnt = 0;
	t->d->connect_port(t->h, P_IN_L, in[0]); t->d->connect_port(t->h, P_IN_R, in[1]);
	t->d->connect_port(t->h, P_OUT_L, out[0]); t->d->connect_port(t->h, P_OUT_R, out[1]);
	while (n < total) {
		for (i = 0; i < 256; i++) in[0][i] = in[1][i] = (float)(amp * sin(w * (n + i)));
		t->d->run(t->h, 256);
		for (i = 0; i < 256; i++, n++)
			if (n >= start) {
				double y = out[ch][i];
				re += y * cos(w * n); im += y * sin(w * n); cnt++;
				if (fabs(y) > pk) pk = fabs(y);
			}
	}
	if (peak) *peak = pk;
	return 2.0 * sqrt(re * re + im * im) / cnt;
}

static double dbv(double x) { return 20 * log10(x > 1e-12 ? x : 1e-12); }

int main(int argc, char **argv)
{
	if (argc >= 9 && !strcmp(argv[1], "resp")) {
		int ch = atoi(argv[2]), a;
		double vol_db = atof(argv[3]), v = pow(10, vol_db / 20), amp = pow(10, (-70 - vol_db) / 20);
		if (amp > 1) { amp = 1; }
		for (a = 9; a < argc; a++) {
			inst_t t;
			double f = atof(argv[a]), y;
			make(&t, FS);
			t.ctl[P_VOL_L] = t.ctl[P_VOL_R] = (float)v; t.ctl[P_TRIM] = atof(argv[4]); t.ctl[P_DSP_HP] = atof(argv[5]);
			t.ctl[P_STAGES] = atof(argv[6]); t.ctl[P_BASS_LIMIT] = atof(argv[7]); t.ctl[P_TREBLE_LIMIT] = atof(argv[8]);
			y = sine(&t, ch, f, amp, 2.0, NULL);
			printf("%g %.4f\n", f, dbv(y / (amp * v)));
			t.d->cleanup(t.h);
		}
		return 0;
	}
	if (argc == 9 && !strcmp(argv[1], "tone")) {
		inst_t t;
		double pk, y;
		make(&t, FS);
		t.ctl[P_VOL_L] = t.ctl[P_VOL_R] = (float)pow(10, atof(argv[5]) / 20); t.ctl[P_TRIM] = atof(argv[6]);
		t.ctl[P_DSP_HP] = atof(argv[7]); t.ctl[P_STAGES] = atof(argv[8]);
		y = sine(&t, atoi(argv[2]), atof(argv[3]), pow(10, atof(argv[4]) / 20), 3.0, &pk);
		printf("%.3f %.3f\n", dbv(y), dbv(pk));
		t.d->cleanup(t.h);
		return 0;
	}
	if (argc == 4 && !strcmp(argv[1], "stress")) {
		inst_t t;
		static float buf[2][8192];
		long total = atol(argv[2]) * FS, n = 0, bad = 0;
		unsigned seed = (unsigned)atoi(argv[3]);
		double pk = 0, ceil = pow(10, TUN_LIM_LIMIT / 20.0);
		struct timespec a, b;
		make(&t, FS);
		/* in place: outputs alias the inputs */
		t.d->connect_port(t.h, P_IN_L, buf[0]); t.d->connect_port(t.h, P_IN_R, buf[1]);
		t.d->connect_port(t.h, P_OUT_L, buf[0]); t.d->connect_port(t.h, P_OUT_R, buf[1]);
		clock_gettime(CLOCK_MONOTONIC, &a);
		while (n < total) {
			long len = 1 + rand_r(&seed) % 4096, i;
			int kind = (n / (FS / 2)) % 8;        /* a new kind of signal every half second */
			if (rand_r(&seed) % 40 == 0) t.ctl[P_VOL_L] = t.ctl[P_VOL_R] = (float)pow(10, -(rand_r(&seed) % 50) / 20.0);
			if (rand_r(&seed) % 90 == 0) t.ctl[P_VOL_R] = (float)pow(10, -(rand_r(&seed) % 50) / 20.0);   /* balance */
			if (rand_r(&seed) % 200 == 0) t.ctl[P_ENABLE] = (float)(rand_r(&seed) % 2);
			if (rand_r(&seed) % 200 == 0) t.ctl[P_DSP_HP] = (float)(rand_r(&seed) % 2);
			for (i = 0; i < len; i++) {
				double ph = (double)(n + i) / FS, s;
				switch (kind) {
				case 0: s = ((n + i) / 400) % 2 ? 1.0 : -1.0; break;                    /* 60 Hz square, full scale */
				case 1: s = sin(2 * M_PI * 45 * ph); break;                             /* full-scale bass */
				case 2: s = (rand_r(&seed) / (double)RAND_MAX) * 2 - 1; break;          /* white noise */
				case 3: s = sin(2 * M_PI * 540 * ph); break;                            /* on a narrow-band limiter */
				case 4: s = (n + i) % 24000 < 3 ? 1.0 : 0.0; break;                     /* clicks */
				case 5: s = 0.0; break;                                                 /* silence (denormals) */
				case 6: s = sin(2 * M_PI * (100 + 9000 * fmod(ph, 0.5)) * ph); break;   /* sweep */
				default: s = 4.0 * sin(2 * M_PI * 120 * ph); break;                     /* over full scale */
				}
				buf[0][i] = (float)s; buf[1][i] = (float)(kind == 2 ? -s : s);
			}
			if (rand_r(&seed) % 500 == 0) buf[0][0] = NAN;
			if (rand_r(&seed) % 500 == 0) buf[1][0] = INFINITY;
			t.d->run(t.h, (unsigned long)len);
			for (i = 0; i < len; i++) {
				double l = buf[0][i], r = buf[1][i];
				if (!isfinite(l) || !isfinite(r)) bad++;
				if (fabs(l) > pk) pk = fabs(l);
				if (fabs(r) > pk) pk = fabs(r);
			}
			n += len;
		}
		clock_gettime(CLOCK_MONOTONIC, &b);
		printf("peak %.6f ceiling %.6f nonfinite %ld cpu_percent %.2f\n", pk, ceil, bad,
		       100.0 * ((b.tv_sec - a.tv_sec) + (b.tv_nsec - a.tv_nsec) * 1e-9) / ((double)total / FS));
		t.d->cleanup(t.h);
		return pk <= ceil * 1.000001 && bad == 0 ? 0 : 1;
	}
	if (argc == 7 && !strcmp(argv[1], "regrow")) {
		/* The sound card's DSP sits behind the plugin: its speaker volume (TRIM dB), then its 100 Hz
		 * high-pass (2nd order, modelled as a Butterworth). The plugin's ceiling holds in front of that
		 * filter, and a high-pass behind a limiter lets peaks grow again: a flat top that the limiter
		 * made sags towards zero, and the next edge starts from there. Prints the peak in dBFS before
		 * and after the high-pass, full volume, over the last two of three seconds. */
		inst_t t;
		static float buf[2][256];
		int wave = atoi(argv[2]);
		double f = atof(argv[3]), amp = pow(10, atof(argv[4]) / 20), trim = pow(10, atof(argv[6]) / 20);
		double pk_in = 0, pk_out = 0;
		coef_t hp = design(F_HP, 100.0, M_SQRT1_2, FS);
		state_t st[2];
		long n = 0, total = 3 * FS, i;
		memset(st, 0, sizeof st);
		make(&t, FS);
		t.ctl[P_ENABLE] = (float)atof(argv[5]);
		t.d->connect_port(t.h, P_IN_L, buf[0]); t.d->connect_port(t.h, P_IN_R, buf[1]);
		t.d->connect_port(t.h, P_OUT_L, buf[0]); t.d->connect_port(t.h, P_OUT_R, buf[1]);
		while (n < total) {
			for (i = 0; i < 256; i++) {
				double ph = fmod(f * (double)(n + i) / FS, 1.0), s;
				s = wave == 0 ? sin(2 * M_PI * ph) : wave == 1 ? (ph < 0.5 ? 1.0 : -1.0) : 2 * ph - 1;
				buf[0][i] = buf[1][i] = (float)(amp * s);
			}
			t.d->run(t.h, 256);
			for (i = 0; i < 256; i++, n++) {
				int c;
				for (c = 0; c < 2; c++) {
					double x = buf[c][i] * trim, y = bq(&hp, &st[c], x);
					if (n < FS) continue;
					if (fabs(x) > pk_in) pk_in = fabs(x);
					if (fabs(y) > pk_out) pk_out = fabs(y);
				}
			}
		}
		printf("%.3f %.3f\n", dbv(pk_in), dbv(pk_out));
		t.d->cleanup(t.h);
		return 0;
	}
	fprintf(stderr, "usage: see the comment at the top of harness.c\n");
	return 2;
}
