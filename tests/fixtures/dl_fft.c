// Host adapters only replace IDF allocation and locking. All math and table
// sharing come from the registry component compiled with its own CMake flags.
#include "dl_rfft.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>

static atomic_int calls, live;
static int fail_at;

void *heap_caps_aligned_alloc(size_t alignment, size_t size, uint32_t caps) {
  assert(caps == 4 || caps == 0x404);
  if (++calls == fail_at)
    return NULL;
  void *p = NULL;
  assert(posix_memalign(&p, alignment, size) == 0);
  ++live;
  return p;
}

void *heap_caps_malloc(size_t size, uint32_t caps) {
  return heap_caps_aligned_alloc(16, size, caps);
}

void heap_caps_free(void *p) {
  if (p) {
    --live;
    free(p);
  }
}

static void check_transform(int n, int pairs) {
  dl_fft_f32_t *a = dl_rfft_f32_init(n, 4);
  dl_fft_f32_t *b = dl_rfft_f32_init(n, 4);
  dl_fft_f32_t *c = dl_rfft_f32_init(n, 0x404);
  assert(a && b && c && a->bitrev_table);
  assert(a->bitrev_size == pairs && b->bitrev_size == pairs);
  assert(a->bitrev_table == b->bitrev_table && a->bitrev_table != c->bitrev_table);
  assert(a->fft_table == b->fft_table && a->rfft_table == b->rfft_table);
  dl_rfft_f32_deinit(a);
  dl_rfft_f32_deinit(c);

  // The direct permutation is the original radix-4 behavior. Require bit
  // equality in both directions and check packed DC and Nyquist independently.
  dl_fft_f32_t direct = *b;
  direct.bitrev_table = NULL;
  direct.bitrev_size = 0;
  float x[n], y[n], original[n];
  int prepared = calls;
  for (int pattern = 0; pattern < 5; ++pattern) {
    for (int i = 0; i < n; ++i) {
      float value = pattern == 0 ? 0 : pattern == 1 ? 1 : pattern == 2 ? (i & 1 ? -1 : 1)
                                   : pattern == 3 ? (i == 3) : ((i * 13) % 31 - 15) / 32768.0f;
      x[i] = y[i] = original[i] = value;
    }
    assert(dl_rfft_f32_run(b, x) == ESP_OK && dl_rfft_f32_run(&direct, y) == ESP_OK);
    assert(memcmp(x, y, sizeof(x)) == 0);
    if (pattern == 1 || pattern == 2)
      assert(x[pattern - 1] == n && x[2 - pattern] == 0);
    assert(dl_irfft_f32_run(b, x) == ESP_OK && dl_irfft_f32_run(&direct, y) == ESP_OK);
    assert(memcmp(x, y, sizeof(x)) == 0);
    for (int i = 0; i < n; ++i)
      assert(fabsf(x[i] - original[i]) < 1e-5f);
  }
  assert(calls == prepared);
  dl_rfft_f32_deinit(b);
  assert(live == 0);
}

static void check_complex(void) {
  // A 512-point complex FFT shares its radix-2 tables with a real 1024.
  dl_fft_f32_t *fft = dl_fft_f32_init(512, 4);
  dl_fft_f32_t *rfft = dl_rfft_f32_init(1024, 4);
  assert(fft && rfft && fft->bitrev_table && fft->bitrev_table == rfft->bitrev_table);
  assert(fft->fft_table == rfft->fft_table);
  dl_rfft_f32_deinit(rfft);
  dl_fft_f32_t direct = *fft;
  direct.bitrev_table = NULL;
  direct.bitrev_size = 0;
  float x[1024] = {0}, y[1024] = {0};
  x[39] = y[39] = 1;
  assert(dl_fft_f32_run(fft, x) == ESP_OK && dl_fft_f32_run(&direct, y) == ESP_OK);
  assert(memcmp(x, y, sizeof(x)) == 0);
  assert(dl_ifft_f32_run(fft, x) == ESP_OK && dl_ifft_f32_run(&direct, y) == ESP_OK);
  assert(memcmp(x, y, sizeof(x)) == 0 && fabsf(x[39] - 1) < 1e-5f);
  dl_fft_f32_deinit(fft);
  assert(live == 0);
}

static void *share_tables(void *arg) {
  dl_fft_f32_t *owner = arg;
  for (int i = 0; i < 64; ++i) {
    dl_fft_f32_t *h = dl_rfft_f32_init(512, 4);
    assert(h && h->bitrev_table == owner->bitrev_table && h->bitrev_size == 120);
    dl_rfft_f32_deinit(h);
  }
  return NULL;
}

int main(void) {
  check_complex();
  check_transform(128, 24);
  check_transform(256, 56);
  check_transform(512, 120);
  check_transform(1024, 240);
  check_transform(2048, 480);

  // A handle plus two mandatory tables and their cache nodes precede the
  // optional permutation. Every failure must unwind or allow direct swaps.
  for (int fail = 1; fail <= 7; ++fail) {
    fail_at = calls + fail;
    dl_fft_f32_t *h = dl_rfft_f32_init(512, 4);
    if (fail <= 5) {
      assert(!h);
    } else {
      assert(h && !h->bitrev_table && h->bitrev_size == 0);
      float data[512] = {1};
      assert(dl_rfft_f32_run(h, data) == ESP_OK && data[0] == 1 && data[1] == 1);
    }
    dl_rfft_f32_deinit(h);
    assert(live == 0);
  }
  fail_at = 0;
  dl_fft_f32_t *owner = dl_rfft_f32_init(512, 4);
  pthread_t t;
  assert(!pthread_create(&t, NULL, share_tables, owner));
  share_tables(owner);
  assert(!pthread_join(t, NULL));
  dl_rfft_f32_deinit(owner);
  assert(live == 0);

  int count = -1;
  int before = calls;
  assert(!dl_gen_bitrev2r_table(65536, 4, &count) && count == 0);
  assert(!dl_gen_bitrev4r_table(65536, 4, &count) && count == 0);
  assert(!dl_rfft_f32_init(1, 4) && !dl_fft_f32_init(INT32_MIN, 4));
  assert(calls == before);
  dl_fft_f32_t *complex = dl_fft_f32_init(65536, 4);
  dl_fft_f32_t *real = dl_rfft_f32_init(131072, 4);
  assert(complex && !complex->bitrev_table && !complex->bitrev_size);
  assert(real && !real->bitrev_table && !real->bitrev_size);
  dl_fft_f32_deinit(complex);
  dl_rfft_f32_deinit(real);
  assert(live == 0);
}
