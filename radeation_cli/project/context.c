/* Kernel of the firmware codec. context.py documents the model and the stream
 * and holds the same algorithm in Python; both must stay in step.
 *
 * Compile with -fwrapv: the mixer relies on 32-bit wraparound. Right shifts of
 * negative numbers must be arithmetic, as they are in GCC and Clang. */
#include <stdint.h>
#include <stdlib.h>

enum {
    CONTEXTS = 7,
    INPUTS = 2 * CONTEXTS + 2,
    CLIP = 2815,
    ROWS = 4096,
    STEPS = 24,
    MIN_REPEAT = 4,
    LONG_REPEAT = 24,
    COUNT_LIMIT = 30
};
#define FRESH 0x80000100u

enum { TRUNCATED = -1, BAD_ENDING = -2, NO_MEMORY = -3 };

typedef struct {
    int32_t history[CONTEXTS][256];
    int32_t weights[3 * ROWS][INPUTS];
    int32_t corrections[2 * 4096][STEPS];
    int32_t repeat[64], long_repeat[64];
    int32_t links[1 << 18];
    uint32_t cells[]; /* CONTEXTS tables of 16 << bits cells */
} Model;

typedef struct {
    uint8_t *coded;
    int64_t size, offset;
    uint32_t low, high, value;
    int reading;
} Coder;

static int32_t clip(int32_t x) {
    return x < -CLIP ? -CLIP : x > CLIP ? CLIP : x;
}

static uint32_t hash(uint32_t h) {
    h *= 0x9E3779B1u;
    h ^= h >> 15;
    h *= 0x85EBCA6Bu;
    return h ^ h >> 13;
}

static int32_t dot(const int32_t *x, const int32_t *w) {
    int32_t total = 0;
    for (int i = 0; i < INPUTS; i++)
        total += x[i] * (w[i] >> 4);
    return clip(total >> 12);
}

static void learn(const int32_t *x, int32_t *w, int32_t error) {
    for (int i = 0; i < INPUTS; i++)
        w[i] += (x[i] * error + 8192) >> 14;
}

/* Code one bit with probability p / 65536 of being one. Return the bit. */
static int code(Coder *s, int bit, uint32_t p) {
    uint32_t middle = s->low + (uint32_t)((uint64_t)(s->high - s->low) * p >> 16);
    if (s->reading)
        bit = s->value <= middle;
    if (bit)
        s->high = middle;
    else
        s->low = middle + 1;
    while ((s->low ^ s->high) >> 24 == 0) {
        if (s->offset + 4 >= s->size)
            return TRUNCATED;
        if (s->reading)
            s->value = s->value << 8 | s->coded[s->offset + 4];
        else
            s->coded[s->offset] = s->low >> 24;
        s->offset++;
        s->low <<= 8;
        s->high = s->high << 8 | 255;
    }
    return bit;
}

/* Find or claim the 16-cell bucket for a context hash. Cell 0 is its tag. */
static uint32_t *find(uint32_t *cells, uint32_t h, uint32_t mask) {
    uint32_t tag = h >> 8 | 1;
    size_t slot = (size_t)((uint64_t)h * 0x2545F491u >> 7 & mask) << 4;
    uint32_t *bucket = cells + slot, *other = cells + (slot ^ 16);
    if (bucket[0] == tag)
        return bucket;
    if (other[0] == tag)
        return other;
    if ((other[1] & 255) < (bucket[1] & 255))
        bucket = other;
    bucket[0] = tag;
    for (int k = 1; k < 16; k++)
        bucket[k] = FRESH;
    return bucket;
}

static void initialize(Model *m, const int32_t *logistic) {
    for (int h = 1; h < 256; h++) {
        int n = 0, ones = 0;
        for (; h >> (n + 1); n++)
            ones += h >> n & 1;
        for (int c = 0; c < CONTEXTS; c++)
            m->history[c][h] = 65536 * (10 * ones + 4) / (10 * n + 8);
    }
    for (int i = 0; i < 3 * ROWS; i++)
        for (int j = 0; j < INPUTS; j++)
            m->weights[i][j] = 8000;
    for (int i = 0; i < 2 * 4096; i++)
        for (int j = 0; j < STEPS; j++)
            m->corrections[i][j] = logistic[clip((j - STEPS / 2) * 256) + CLIP];
    for (int i = 0; i < 64; i++) {
        m->repeat[i] = 65536 - 32768 / (i + 2);
        m->long_repeat[i] = 65000;
    }
    for (int i = 0; i < 1 << 18; i++)
        m->links[i] = -1;
}

static int64_t run(Model *m, uint8_t *raw, int64_t raw_size, Coder *coder, uint32_t mask,
                   const int32_t *logit, const int32_t *logistic, const int32_t *rate) {
    size_t table = ((size_t)mask + 1) << 4;
    int32_t x[INPUTS] = {0};
    uint32_t *base[CONTEXTS];
    uint32_t recent = 0;            /* Last four bytes, newest lowest. */
    int64_t source = 0, length = 0; /* Position and length of the current repeat. */
    int reading = coder->reading;

    x[INPUTS - 1] = 256;
    for (int64_t pos = 0; pos < raw_size; pos++) {
        if (pos >= MIN_REPEAT) {
            int32_t *link = &m->links[hash(recent) >> 14];
            if (length == 0) {
                source = *link;
                while (length < 400 && length < source
                       && raw[source - 1 - length] == raw[pos - 1 - length])
                    length++;
                if (length < MIN_REPEAT)
                    length = 0;
            }
            *link = (int32_t)pos;
        }
        int expected = length ? raw[source] : 0;

        int byte = -1;
        if (length >= LONG_REPEAT) {
            int32_t *p = &m->long_repeat[length >> 4 < 63 ? length >> 4 : 63];
            int bit = code(coder, !reading && raw[pos] == expected, *p);
            if (bit < 0)
                return bit;
            if (bit) {
                *p += (65535 - *p) >> 5;
                byte = expected;
            } else {
                *p -= *p >> 5;
                length = 0;
            }
        }

        if (byte < 0) {
            uint32_t c1 = recent & 255, c2 = recent >> 8 & 255;
            uint32_t hashes[CONTEXTS] = {
                0, c1, c2, recent & 0xffff, recent & 0xffe0, recent & 0xff00ff, recent & 0xffff0000};
            int strength = length ? (length < 28 ? 1 + (int)(length >> 1) : 15) : 0;
            uint32_t pair = hash((recent & 0xffff) << 8);
            uint32_t prefix = 1, node = 1; /* Bits so far in this byte and in this nibble. */
            for (int plane = 7; plane >= 0; plane--) {
                if (plane == 7 || plane == 3) {
                    uint32_t salt = plane == 3 ? prefix * 0x1F35A7BDu : 0;
                    node = 1;
                    for (int c = 0; c < CONTEXTS; c++)
                        base[c] = find(m->cells + c * table,
                                       hash(hashes[c] + c * 0x3C6EF372u + 1 + salt), mask);
                }

                for (int c = 0; c < CONTEXTS; c++) {
                    uint32_t cell = base[c][node];
                    x[2 * c] = logit[cell >> 20];
                    x[2 * c + 1] = logit[m->history[c][cell >> 8 & 255] >> 4];
                }
                int predicted = expected >> plane & 1;
                int32_t *trust = &m->repeat[length < 63 ? length : 63];
                x[INPUTS - 2] = !length ? 0 : predicted ? logit[*trust >> 4] : -logit[*trust >> 4];

                /* Three weight rows: repeat state, partial byte, older byte. */
                int32_t *w0 = m->weights[(strength * 2 + predicted) * 8 + plane];
                int32_t *w1 = m->weights[ROWS + prefix + 256 * (c1 >> 5)];
                int32_t *w2 = m->weights[2 * ROWS + c2];
                int32_t s0 = dot(x, w0), s1 = dot(x, w1), s2 = dot(x, w2);
                int32_t sum = s0 + s1 + s2;
                int32_t mixed = sum / 3 - (sum % 3 < 0); /* Rounds down. */

                int32_t at = mixed + STEPS / 2 * 256;
                at = at < 0 ? 0 : at > (STEPS - 1) * 256 - 1 ? (STEPS - 1) * 256 - 1 : at;
                int32_t step = at >> 8, part = at & 255;
                int32_t *a = &m->corrections[prefix | strength << 8][step];
                int32_t *b = &m->corrections[4096 + (hash(pair + prefix) & 4095)][step];
                int32_t pa = (a[0] * (256 - part) + a[1] * part) >> 8;
                int32_t pb = (b[0] * (256 - part) + b[1] * part) >> 8;
                int32_t p = (2 * logistic[mixed + CLIP] + pa + pb + 2) >> 2;
                p = p < 1 ? 1 : p > 65535 ? 65535 : p;
                int bit = code(coder, reading ? 0 : raw[pos] >> plane & 1, p);
                if (bit < 0)
                    return bit;

                int32_t target = bit * 65535;
                learn(x, w0, target - logistic[s0 + CLIP]);
                learn(x, w1, target - logistic[s1 + CLIP]);
                learn(x, w2, target - logistic[s2 + CLIP]);
                a += part >> 7;
                b += part >> 7;
                *a += (target - *a) >> 4;
                *b += (target - *b) >> 4;
                if (length) {
                    if (bit == predicted) {
                        *trust += (65535 - *trust) >> 6;
                    } else {
                        *trust -= *trust >> 6;
                        length = 0;
                    }
                }
                for (int c = 0; c < CONTEXTS; c++) {
                    uint32_t cell = base[c][node];
                    int32_t q = cell >> 16, h = cell >> 8 & 255, n = cell & 255;
                    int32_t *seen = &m->history[c][h];
                    *seen += (target - *seen) >> 6;
                    q += (int32_t)(((int64_t)(target - q) * rate[n]) >> 16);
                    h = h << 1 | bit;
                    if (h > 255)
                        h = (h & 127) | 128; /* Keep the last seven bits. */
                    base[c][node] = (uint32_t)q << 16 | h << 8 | (n < COUNT_LIMIT ? n + 1 : COUNT_LIMIT);
                }
                node = node * 2 + bit;
                prefix = prefix * 2 + bit;
            }
            byte = prefix & 255;
        }

        if (reading)
            raw[pos] = byte;
        if (length) {
            length = length < 65535 ? length + 1 : 65535;
            source++;
        }
        recent = recent << 8 | byte;
    }

    if (reading) {
        if (coder->offset + 4 != coder->size || coder->value != coder->high)
            return BAD_ENDING;
    } else {
        for (int i = 0; i < 4; i++)
            coder->coded[coder->offset + i] = coder->high >> (24 - 8 * i);
    }
    return coder->offset + 4;
}

/* Fill coded from raw, or raw from coded. Return the coded length or an error.
 * The caller provides at least four coded bytes and bits <= 22. */
int64_t radeation_codec(uint8_t *raw, int64_t raw_size, uint8_t *coded, int64_t coded_size,
                        int reading, int bits,
                        const int32_t *logit, const int32_t *logistic, const int32_t *rate) {
    size_t cells = (size_t)CONTEXTS * 16 << bits;
    Model *m = calloc(1, sizeof(Model) + cells * sizeof(uint32_t));
    if (!m)
        return NO_MEMORY;
    initialize(m, logistic);
    Coder coder = {coded, coded_size, 0, 0, 0xffffffffu, 0, reading};
    if (reading)
        for (int i = 0; i < 4; i++)
            coder.value = coder.value << 8 | coded[i];
    int64_t result = run(m, raw, raw_size, &coder, (1u << bits) - 1, logit, logistic, rate);
    free(m);
    return result;
}
