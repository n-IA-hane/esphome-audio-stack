"""Host checks against the independent NumPy calibration implementation."""

from pathlib import Path
import subprocess

import pytest

np = pytest.importorskip("numpy")
DSP = Path(__file__).resolve().parents[1] / "esphome/components/esp_audio_stack"


@pytest.fixture(scope="module")
def calibrate(tmp_path_factory):
    directory = tmp_path_factory.mktemp("wake-fit")
    source = directory / "check.cpp"
    binary = directory / "check"
    source.write_text(r"""
#include "wake_fit.h"
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <vector>
using namespace esphome::esp_audio_stack;

static WakeFit fit;
static WakeFit::Matrix matrix;
static WakeFit::Matrix &acquire() { return matrix; }
static_assert(sizeof(WakeFit) <= 24 * 1024);
static int remaining;
bool poll() { return --remaining > 0; }

int main(int argc, char **argv) {
  assert(argc == 4);
  size_t n = std::atoi(argv[1]);
  remaining = std::atoi(argv[2]);
  const bool spectrum = std::atoi(argv[3]);
  std::vector<int16_t> pcm(n * 3);
  auto *a = pcm.data(), *b = a+n, *r = b+n;
  float results[208 + 129 + 1]{};
  assert(std::fread(a, 2, n*3, stdin) == n*3);
  if (!fit.fit(a,b,r,n,results,acquire,poll)) {
    std::fprintf(stderr, "training %s", fit.error());
    return 1;
  }
  assert(std::fread(a, 2, n*3, stdin) == n*3);
  if (!fit.validate(a,b,r,n,results,spectrum ? results+208 : nullptr,
                    spectrum ? results+337 : nullptr,poll)) {
    std::fprintf(stderr, "validation %s", fit.error());
    return 1;
  }
  std::fwrite(results, sizeof(results), 1, stdout);
}
""")
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            "-DWAKE_FIT_TEST",
            "-I",
            str(DSP),
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
    )

    def run(train, second, *, polls=1000000, spectrum=True, error=None):
        result = subprocess.run(
            [str(binary), str(len(train)), str(polls), str(int(spectrum))],
            input=train.T.tobytes() + second.T.tobytes(),
            capture_output=True,
            timeout=10,
        )
        if error is not None:
            assert result.returncode == 1 and error in result.stderr.decode()
            return
        assert result.returncode == 0, result.stderr.decode()
        return np.frombuffer(result.stdout, dtype=np.float32)

    return run


def recording(seed, n):
    rng = np.random.default_rng(seed)
    b, r = rng.normal(size=(2, n)) * 1200
    d = b * np.abs(b) / 4096
    a = (
        0.6 * np.roll(b, 3)
        - 0.25 * np.roll(r, 19)
        + 0.15 * np.roll(d, -8)
        + rng.normal(size=n) * 35
    )
    return np.column_stack((a, b, r)).astype(np.int16)


@pytest.mark.parametrize("count", (32001, 64000))
def test_reference_calibration(calibrate, count):
    from tools.calibrate_wake_filter import fit, microphone_balance, residual_spectrum

    train, second = recording(1, count), recording(2, count)
    result = calibrate(train, second)
    weights = fit(train)
    np.testing.assert_allclose(result[:208], weights, atol=2e-5)
    np.testing.assert_allclose(
        result[208:337], residual_spectrum(second, weights), atol=1e-6, rtol=0.001
    )
    assert result[-1] == pytest.approx(microphone_balance(second))
    plain = calibrate(train, second, spectrum=False)
    np.testing.assert_array_equal(plain[:208], result[:208])
    assert not plain[208:].any()


def test_rejects_bad_recordings_and_cancellation(calibrate):
    train = recording(7, 32000)
    bad = train.copy()
    bad[:, 0] = 1000
    calibrate(bad, train, error="training Insufficient playback")
    bad[11, 0] = -32768
    calibrate(train, bad, error="validation Clipping")
    calibrate(train[:31999], train, error="training Expected 2")
    calibrate(train, train, polls=100, error="training Cancelled")
    unrelated = train.copy()
    unrelated[:, 0] = np.roll(train[:, 0], 1024)
    calibrate(unrelated, train, error="training Unstable fit")
    calibrate(train, unrelated, spectrum=False, error="validation Insufficient")


@pytest.mark.parametrize("spectrum", (False, True))
def test_independent_validation_rejects_bad_take(calibrate, spectrum):
    train = recording(12, 64000)
    second = recording(99, 64000)

    def rejected(samples, message):
        calibrate(train, samples, spectrum=spectrum, error="validation " + message)

    quiet = second.copy()
    quiet[:, 2] //= 16
    rejected(quiet, "Insufficient playback")
    clipped = second.copy()
    clipped[-1, 1] = 32760
    rejected(clipped, "Clipping")
    # Keep levels and playback intact but move the first path by 1 ms.
    changed = second.copy()
    changed[:, 0] = np.roll(second[:, 0], 16)
    rejected(changed, "Insufficient validation echo rejection")


def test_low_noise_profile_drives_tracking(calibrate, tmp_path):
    """Feed the estimated ratio to the production runtime tracker."""
    from tools.calibrate_wake_filter import residual_spectrum

    def take(seed):
        rng = np.random.default_rng(seed)
        b, ref = rng.integers(-3000, 3001, size=(2, 64000))
        a = np.rint(0.7 * b + 0.1 * ref)
        return np.column_stack((a, b, ref)).astype(np.int16)

    train, second = take(71), take(72)
    result = calibrate(train, second)
    # Near the quantization floor use an absolute tolerance, especially at DC.
    expected = residual_spectrum(second, result[:208])
    np.testing.assert_allclose(result[208:337], expected, atol=1e-8, rtol=0.005)

    # Tracking uses only PCM power. Keep the unneeded ESP FFT and heap APIs
    # declaration-only so a dependency on either would fail this host link.
    (tmp_path / "esphome/core").mkdir(parents=True)
    (tmp_path / "esphome/core/defines.h").write_text(
        "#define USE_ESP_AUDIO_STACK_WAKE_SPECTRUM\n"
        "#define USE_ESP_AUDIO_STACK_WAKE_TRACKING\n"
    )
    (tmp_path / "esp_heap_caps.h").write_text("""
constexpr int MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2;
void *heap_caps_aligned_alloc(size_t, size_t, int);
void heap_caps_free(void *);
""")
    (tmp_path / "dl_rfft.h").write_text("""
constexpr int ESP_OK=0;
struct dl_fft_f32_t;
dl_fft_f32_t *dl_rfft_f32_init(int, int);
void dl_rfft_f32_deinit(dl_fft_f32_t *);
int dl_rfft_f32_run(dl_fft_f32_t *, float *);
int dl_irfft_f32_run(dl_fft_f32_t *, float *);
""")
    source = tmp_path / "track.cpp"
    source.write_text(r"""
#include "wake_residual.h"
#include <cassert>
#include <cstdio>
using esphome::esp_audio_stack::WakeResidual;

int main() {
  float balance;
  assert(std::fread(&balance, sizeof(balance), 1, stdin) == 1);
  WakeResidual tracker{};
  tracker.clear();
  int16_t pcm[3][256];
  for (int pass = 0; pass < 2; ++pass) {
    for (int frame = 0; frame < 250; ++frame) {
      assert(std::fread(pcm, sizeof(pcm), 1, stdin) == 1);
      const float previous = tracker.scale(255);
      tracker.track(pcm[0], pcm[1], pcm[2], balance);
      assert(std::abs(previous - tracker.scale(0)) < 1.e-6f);
    }
    const float expected = pass ? 1.f / 1.05f : 1.f;
    assert(std::abs(tracker.scale(255) - expected) < .01f);
  }
}
""")
    binary = tmp_path / "track"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(tmp_path),
            "-I",
            str(DSP),
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
    )
    drift = second.copy()
    drift[:, 0] = np.rint(drift[:, 0] * 1.05)
    pcm = np.vstack((second, drift)).reshape(-1, 256, 3).transpose(0, 2, 1)
    subprocess.run(
        [str(binary)], input=result[-1].tobytes() + pcm.tobytes(), check=True
    )


def test_exact_q8_and_native_fft_contract(tmp_path):
    """Check all tail sizes plus the S3 FFT adapter against an independent DFT."""
    (tmp_path / "esp_heap_caps.h").write_text("""
constexpr int MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2;
""")
    (tmp_path / "dl_rfft.h").write_text(r"""
#include <cassert>
#include <complex>
constexpr int ESP_OK=0;
struct dl_fft_f32_t {};
inline int handles=0, transforms=0;
inline bool fail_init=false, fail_run=false;
inline dl_fft_f32_t *dl_rfft_f32_init(int n, int caps) {
  assert(n==256 && caps==3);
  if (fail_init) return nullptr;
  ++handles;
  return new dl_fft_f32_t;
}
inline void dl_rfft_f32_deinit(dl_fft_f32_t *handle) {
  assert(handles==1);
  --handles;
  delete handle;
}
inline int dl_rfft_f32_run(dl_fft_f32_t *handle, float *x) {
  assert(handle && handles==1 && reinterpret_cast<uintptr_t>(x)%16==0);
  ++transforms;
  if (fail_run) return -1;
  float out[256];
  for (int k=0;k<=128;++k) {
    auto omega=std::polar(1., -2*3.141592653589793*k/256);
    std::complex<double> z{};
    for (int t=255;t>=0;--t) z=z*omega+double(x[t]);
    out[k==128 ? 1 : 2*k]=z.real();
    if (k>0 && k<128) out[2*k+1]=z.imag();
  }
  std::copy_n(out,256,x);
  return ESP_OK;
}
""")
    source = tmp_path / "native.cpp"
    source.write_text(r"""
#include "wake_fit.h"
#include <cstdio>
#include <random>
using namespace esphome::esp_audio_stack;

static WakeFit fit;
static WakeFit::Matrix matrix;
static WakeFit::Matrix &acquire() { return matrix; }
bool cancel_after_first_hop() { return transforms == 0; }

int main() {
  std::mt19937 rng(98);
  constexpr int32_t limit=(1<<27)-1;
  std::uniform_int_distribution<int32_t> sample(-limit,limit);
  int32_t x[256], y[256];
  for (int trial=0;trial<1000;++trial) {
    int64_t scalar=0;
    for (int i=0;i<256;++i) {
      x[i]=trial<2 ? limit : sample(rng);
      y[i]=trial<2 ? (trial ? limit : -limit) : sample(rng);
      scalar+=int64_t(x[i])*y[i];
      assert(wake_fit_detail::dot(x,y,i+1)==scalar);
    }
  }

  constexpr size_t n=32000;
  int16_t pcm[3][n];
  assert(std::fread(pcm,sizeof(pcm),1,stdin)==1);
  float weights[208], native[129], fallback[129];
  auto check=[&](float *bins, WakeFit::Poll poll=nullptr) {
    return fit.validate(pcm[0],pcm[1],pcm[2],n,weights,bins,nullptr,poll);
  };
  assert(fit.fit(pcm[0],pcm[1],pcm[2],n,weights,acquire));
  assert(std::fread(pcm,sizeof(pcm),1,stdin)==1);
  assert(!check(native,cancel_after_first_hop) && handles==0 && transforms==2);
  assert(!std::strcmp(fit.error(),"Cancelled"));
  fail_run=true;
  assert(!check(native) && handles==0 && transforms==3);
  assert(!std::strcmp(fit.error(),"Residual FFT failed"));
  fail_run=false;
  transforms=0;
  assert(check(native) && handles==0 && transforms==498);
  fail_init=true;
  assert(check(fallback) && handles==0 && transforms==498);
  for (int k=0;k<=128;++k)
    assert(std::abs(native[k]-fallback[k])<=1.e-8f+1.e-4f*fallback[k]);
}
""")
    binary = tmp_path / "native"
    subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-Os",
            "-DWAKE_FIT_TEST",
            "-DCONFIG_IDF_TARGET_ESP32S3",
            "-I",
            str(tmp_path),
            "-I",
            str(DSP),
            str(source),
            "-o",
            str(binary),
        ],
        check=True,
    )
    pcm = b"".join(recording(seed, 32000).T.tobytes() for seed in (56, 57))
    subprocess.run([str(binary)], input=pcm, check=True, timeout=10)
