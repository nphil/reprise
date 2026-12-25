/* The slow parts of a picture comparison, compiled: canonical._area_means and recurrence's picture_excess, descriptor
 * and spatial_information.
 *
 * Every number is the one numpy gives there, to the last bit: the same operations in the same order, in the same
 * precision (so build without -ffast-math and with -ffp-contract=off). The numpy code stays the definition; the tests
 * compare the bytes. A function answers 0 when it did the work and 1 when the shape is one it does not take, and the
 * caller then uses numpy. Called through ctypes, which lets the other threads of the app run meanwhile.
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#if defined(__x86_64__) && defined(__GLIBC__)
#define FAST __attribute__((target_clones("avx2", "default")))
#else
#define FAST
#endif

#define MAX_SEGMENT 129 /* a longer run of rows is summed by numpy in halves; no picture has cells that tall */

/* Whether the cells between ``edges`` are whole samples, all of one size: numpy adds those directly. */
static int whole(const double *edges, const int64_t *index, int cells) {
    const int64_t step = index[1] - index[0];
    if (step <= 0) return 0;
    for (int k = 0; k <= cells; k++)
        if (edges[k] != (double)index[k]) return 0;
    for (int k = 1; k < cells; k++)
        if (index[k + 1] - index[k] != step) return 0;
    return 1;
}

static void place(const double *edges, int64_t *index, int cells, int64_t size) {
    for (int k = 0; k <= cells; k++) {
        const int64_t at = (int64_t)floor(edges[k]);
        index[k] = at < size ? at : size;
    }
}

/* One row's sums over the cells: the samples before each edge (exact), plus the covered part of the cut sample.
 * ``before`` holds the sum of the samples before each one: one addition per sample, whatever the cells. */
#define ROW(name, type)                                                                                              \
    FAST static void name(const type *restrict row, const double *restrict edges, const int64_t *restrict index,     \
                          int cells, int64_t size, uint32_t *restrict before, double *restrict out) {                \
        uint32_t total = 0;                                                                                          \
        for (int64_t x = 0; x < index[cells]; x++) {                                                                 \
            before[x] = total;                                                                                       \
            total += row[x];                                                                                         \
        }                                                                                                            \
        before[index[cells]] = total;                                                                                \
        double last = 0;                                                                                             \
        for (int k = 0; k <= cells; k++) {                                                                           \
            const int64_t at = index[k];                                                                             \
            const double cut = at < size ? (double)row[at] * (edges[k] - (double)at) : 0.0;                          \
            const double upto = (double)before[at] + cut;                                                            \
            if (k) out[k - 1] = upto - last;                                                                         \
            last = upto;                                                                                             \
        }                                                                                                            \
    }
ROW(row_u8, uint8_t)
ROW(row_u16, uint16_t)

FAST static void add(double *restrict to, const double *restrict from, int n) {
    for (int i = 0; i < n; i++) to[i] += from[i];
}

/* The sum of ``rows`` rows of ``n`` values, in the order numpy's reduceat adds them: the first plus the pairwise sum
 * of the others. ``work`` holds nine rows. */
FAST static void segment(const double *data, int64_t rows, int n, double *restrict out, double *restrict work) {
    memcpy(out, data, sizeof(double) * n);
    const int64_t rest = rows - 1;
    const double *a = data + n;
    if (rest <= 0) return;
    double *sum = work + 8 * (int64_t)n;
    int64_t i;
    if (rest < 8) {
        memcpy(sum, a, sizeof(double) * n);
        for (i = 1; i < rest; i++) add(sum, a + i * n, n);
    } else {
        memcpy(work, a, sizeof(double) * n * 8);
        for (i = 8; i < rest - rest % 8; i += 8)
            for (int k = 0; k < 8; k++) add(work + (int64_t)k * n, a + (i + k) * n, n);
        const double *w = work;
        for (int x = 0; x < n; x++)
            sum[x] = ((w[x] + w[n + x]) + (w[2 * n + x] + w[3 * n + x])) +
                     ((w[4 * n + x] + w[5 * n + x]) + (w[6 * n + x] + w[7 * n + x]));
        for (; i < rest; i++) add(sum, a + i * n, n);
    }
    add(out, sum, n);
}

/* The canonical cells of one plane as float32: canonical._area_means, the scale to 8 bits and, for a full-range frame,
 * the map onto the limited range (``low + (v - zero) * gain``; ``full`` 0 leaves it out, 1 is luma, 2 is colour). */
FAST int reprise_plane(const uint8_t *data, int64_t height, int64_t width, int64_t stride, int bytes,
                       const double *row_edges, int rows, const double *column_edges, int columns, double scale, int full,
                       double gain, float *out) {
    if (rows < 1 || columns < 1 || (bytes != 1 && bytes != 2)) return 1;
    const int64_t top = (int64_t)floor(row_edges[0]);
    int64_t bottom = (int64_t)ceil(row_edges[rows]);
    if (bottom > height) bottom = height;
    const int64_t size = bottom - top;
    if (top < 0 || size < 1 || column_edges[0] < 0 || width > 65536) return 1; /* a row's sum fits 32 bits */
    const size_t n = (size_t)columns;
    double *edges = malloc(sizeof(double) * (size_t)(rows + 1));
    int64_t *index = malloc(sizeof(int64_t) * (size_t)(rows + 1)), *across = malloc(sizeof(int64_t) * (n + 1));
    double *block = malloc(sizeof(double) * n * (MAX_SEGMENT + 1)), *work = malloc(sizeof(double) * n * 13);
    uint32_t *line = malloc(sizeof(uint32_t) * ((size_t)width + 1));
    int refused = 1;
    if (!edges || !index || !across || !block || !work || !line) goto done;
    for (int k = 0; k <= rows; k++) edges[k] = row_edges[k] - (double)top;
    place(edges, index, rows, size);
    place(column_edges, across, columns, width);
    for (int k = 0; k < rows; k++)
        if (index[k + 1] < index[k] || index[k + 1] - index[k] > MAX_SEGMENT) goto done;
    for (int k = 0; k < columns; k++)
        if (across[k + 1] < across[k]) goto done;
    {
        const int plain = whole(edges, index, rows);
        double *part = work + 9 * n, *before = part + n, *upto = before + n, *total = upto + n;
        memset(total, 0, sizeof(double) * n); /* the sum of the rows before the current edge */
        for (int k = 0; k <= rows; k++) {
            const int64_t from = k ? index[k - 1] : 0, count = index[k] - from;
            /* The rows up to the edge, and the one it cuts; the first was read as the one the edge before it cut. */
            for (int64_t y = k ? 1 : 0; y <= count && from + y < size; y++) {
                const uint8_t *row = data + (top + from + y) * stride;
                if (bytes == 1)
                    row_u8(row, column_edges, across, columns, width, line, block + y * n);
                else
                    row_u16((const uint16_t *)row, column_edges, across, columns, width, line, block + y * n);
            }
            if (plain) {
                if (k) {
                    memcpy(part, block, sizeof(double) * n);
                    for (int64_t y = 1; y < count; y++) add(part, block + y * n, columns);
                }
            } else {
                if (count > 0) {
                    segment(block, count, columns, part, work);
                    add(total, part, columns);
                }
                const double cover = edges[k] - (double)index[k];
                if (index[k] < size) {
                    const double *cut = block + count * n;
                    for (size_t x = 0; x < n; x++) upto[x] = total[x] + cut[x] * cover;
                } else {
                    memcpy(upto, total, sizeof(double) * n);
                }
                for (size_t x = 0; x < n; x++) part[x] = upto[x] - before[x];
                memcpy(before, upto, sizeof(double) * n);
            }
            if (k) {
                const double tall = row_edges[k] - row_edges[k - 1];
                float *to = out + (size_t)(k - 1) * n;
                for (size_t x = 0; x < n; x++) {
                    double value = part[x] / (tall * (column_edges[x + 1] - column_edges[x])) * scale;
                    if (full == 1) value = 16 + value * gain;
                    if (full == 2) value = 128 + (value - 128) * gain;
                    to[x] = (float)value;
                }
            }
            if (index[k] < size && count > 0) memmove(block, block + count * n, sizeof(double) * n);
        }
    }
    refused = 0;
done:
    free(edges), free(index), free(across), free(block), free(work), free(line);
    return refused;
}

/* recurrence._integral of one kind of value per cell: ``kind`` 0 its size, 1 whether it is over ``level``, 2 itself. */
FAST static void integrate(const float *residual, int h, int w, int kind, float level, double *restrict sums) {
    const int64_t line = w + 1;
    memset(sums, 0, sizeof(double) * (size_t)line);
    for (int y = 0; y < h; y++) {
        const float *row = residual + (int64_t)y * w;
        double *to = sums + (y + 1) * line, total = 0;
        to[0] = 0;
        for (int x = 0; x < w; x++) {
            total += kind == 0 ? (double)fabsf(row[x]) : kind == 1 ? (double)(fabsf(row[x]) > level) : (double)row[x];
            to[x + 1] = total;
        }
        const double *above = to - line;
        for (int x = 1; x <= w; x++) to[x] = above[x] + to[x];
    }
}

/* The edges of recurrence._grid: 0, then every ``size`` cells from ``offset``, then the end. */
static int grid(int length, int size, int offset, int *edges) {
    int n = 0;
    edges[n++] = 0;
    for (int at = offset; at < length; at += size)
        if (at > 0) edges[n++] = at;
    edges[n++] = length;
    return n - 1;
}

static double local_max(const double *sums, int h, int w, int size, int *ys, int *xs) {
    const int64_t line = w + 1;
    double worst = 0;
    for (int oy = 0; oy <= size / 2; oy += size / 2)
        for (int ox = 0; ox <= size / 2; ox += size / 2) {
            const int down = grid(h, size, oy, ys), across = grid(w, size, ox, xs);
            for (int i = 0; i < down; i++) {
                const double *top = sums + ys[i] * line, *bottom = sums + ys[i + 1] * line;
                for (int j = 0; j < across; j++) {
                    const double sum = bottom[xs[j + 1]] - top[xs[j + 1]] - bottom[xs[j]] + top[xs[j]];
                    const double mean = sum / (double)((ys[i + 1] - ys[i]) * (xs[j + 1] - xs[j]));
                    if (mean > worst) worst = mean;
                }
            }
        }
    return worst;
}

static double signed_max(const double *sums, int h, int w, int size) {
    const int64_t line = w + 1;
    double worst = 0;
    for (int y = 0;; y += size / 2) {
        const int last = y >= h - size, at = last ? h - size : y;
        const double *top = sums + at * line, *bottom = sums + (at + size) * line;
        for (int x = 0;; x += size / 2) {
            const int end = x >= w - size, from = end ? w - size : x;
            const double sum = fabs(bottom[from + size] - top[from + size] - bottom[from] + top[from]);
            if (sum > worst) worst = sum;
            if (end) break;
        }
        if (last) break;
    }
    return worst / (double)(size * size);
}

/* recurrence.picture_excess for one plane pair: ``worst`` comes in as the planes before left it. The metrics come in
 * the order of ``limits`` (peak, local4, local8, concentration8, signed8, signed16, signed32), and the work stops at
 * the first that puts ``worst`` over ``near``. */
FAST int reprise_excess(const float *left, const float *right, int h, int w, const double *limits, float level,
                        double near, double *worst) {
    if (h < 32 || w < 32) return 1;
    const size_t cells = (size_t)h * (size_t)w;
    float *residual = malloc(sizeof(float) * cells);
    double *sums = malloc(sizeof(double) * ((size_t)h + 1) * ((size_t)w + 1));
    int *ys = malloc(sizeof(int) * ((size_t)h + 3)), *xs = malloc(sizeof(int) * ((size_t)w + 3));
    const int refused = !residual || !sums || !ys || !xs;
    if (!refused) {
        float peak = 0;
        for (size_t i = 0; i < cells; i++) {
            residual[i] = left[i] - right[i];
            const float size = fabsf(residual[i]);
            peak = size > peak ? size : peak;
        }
        for (int metric = 0; metric < 7; metric++) {
            double value = peak;
            if (metric == 1) integrate(residual, h, w, 0, level, sums);
            if (metric == 3) integrate(residual, h, w, 1, level, sums);
            if (metric == 4) integrate(residual, h, w, 2, level, sums);
            if (metric >= 1 && metric <= 3) value = local_max(sums, h, w, metric == 1 ? 4 : 8, ys, xs);
            if (metric >= 4) value = signed_max(sums, h, w, 8 << (metric - 4));
            value /= limits[metric];
            if (value > *worst) *worst = value;
            if (*worst > near) break;
        }
    }
    free(residual), free(sums), free(ys), free(xs);
    return refused;
}

/* Whether sums of these values are exact in double precision, whatever the order: each is zero or large enough (and
 * small enough) that all are whole multiples of 2^-32 and a plane of them stays under 2^20. */
FAST static int summable(const float *values, size_t count) {
    int odd = 0;
    for (size_t i = 0; i < count; i++) {
        const float size = fabsf(values[i]);
        odd |= !(size == 0 || (size >= 0x1p-8f && size < 1024));
    }
    return !odd && count < 0x1p20;
}

/* recurrence.descriptor for one plane: the means of its 4 x 4 tiles, split as numpy.array_split does. */
int reprise_tiles(const float *plane, int h, int w, float *out) {
    if (h < 4 || w < 4 || !summable(plane, (size_t)h * (size_t)w)) return 1;
    for (int i = 0, top = 0; i < 4; i++) {
        const int tall = h / 4 + (i < h % 4);
        for (int j = 0, left = 0; j < 4; j++) {
            const int wide = w / 4 + (j < w % 4);
            double sum = 0;
            for (int y = top; y < top + tall; y++) {
                const float *row = plane + (int64_t)y * w + left;
                double part = 0;
                for (int x = 0; x < wide; x++) part += row[x];
                sum += part;
            }
            *out++ = (float)(sum / (double)(tall * wide));
            left += wide;
        }
        top += tall;
    }
    return 0;
}

/* numpy's pairwise sum of the squared distances from ``mean``. */
FAST static double leaf(const float *v, int64_t n, double mean) {
    double r[8] = {0}, total;
    int64_t i;
    if (n < 8) {
        total = -0.0;
        for (i = 0; i < n; i++) total += ((double)v[i] - mean) * ((double)v[i] - mean);
        return total;
    }
    for (int k = 0; k < 8; k++) r[k] = ((double)v[k] - mean) * ((double)v[k] - mean);
    for (i = 8; i < n - n % 8; i += 8)
        for (int k = 0; k < 8; k++) {
            const double far = (double)v[i + k] - mean;
            r[k] += far * far;
        }
    total = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
    for (; i < n; i++) total += ((double)v[i] - mean) * ((double)v[i] - mean);
    return total;
}

static double squares(const float *v, int64_t n, double mean) {
    if (n <= 128) return leaf(v, n, mean);
    int64_t half = n / 2;
    half -= half % 8;
    return squares(v, half, mean) + squares(v + half, n - half, mean);
}

/* The population standard deviation of one plane (recurrence.spatial_information). */
FAST int reprise_deviation(const float *plane, int h, int w, double *out) {
    const size_t count = (size_t)h * (size_t)w;
    if (h < 1 || w < 1 || !summable(plane, count)) return 1;
    double sum = 0;
    for (size_t i = 0; i < count; i++) sum += plane[i];
    const double mean = sum / (double)count;
    *out = sqrt(squares(plane, (int64_t)count, mean) / (double)count);
    return 0;
}
