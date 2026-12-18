"""Contract checks for the optional wake-word filter."""

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
DSP = ROOT / "esphome/components/esp_audio_stack"


def test_identification_rejects_bad_audio_and_recovers_known_delays():
    np = pytest.importorskip("numpy")
    from tools.calibrate_wake_filter import fit

    rng = np.random.default_rng(42)
    b, r = rng.normal(size=(2, 48000)) * 1200
    a = 0.6 * np.roll(b, 3) - 0.25 * np.roll(r, 19)
    triple = np.column_stack((a, b, r))
    w = np.array(fit(triple))
    assert w[48 - 3] == pytest.approx(0.6, abs=0.01)
    assert w[96 + 52 - 19] == pytest.approx(-0.25, abs=0.01)
    with pytest.raises(ValueError, match="Insufficient"):
        fit(np.zeros_like(triple))
    with pytest.raises(ValueError, match="two seconds"):
        fit(triple[:100])
    with pytest.raises(ValueError, match="echo rejection"):
        fit(rng.normal(size=triple.shape) * 1200)
    triple[4, 0] = -32768
    with pytest.raises(ValueError, match="Clipping"):
        fit(triple)


def write_dsp_headers(tmp_path, target):
    # Expose only the safe symbols for each target. P4 must not call the
    # generic biquad (ARP4), the decimating ARP4 FIR, or Xtensa assembly.
    # Host stand-ins use ESP-DSP's oldest-first FIR and biquad equations.
    for folder in ("esphome/core", "esphome/components/microphone"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "esphome/core/defines.h").write_text(
        "#define USE_ESP_AUDIO_STACK_WAKE_FILTER\n"
        f"#define CONFIG_IDF_TARGET_{target} 1\n"
    )
    (tmp_path / "esphome/components/microphone/microphone.h").write_text("""
#include <cstdint>
namespace esphome::microphone {
struct Microphone {
 bool running=true, muted=false;
 bool is_running() const{return running;}
 bool get_mute_state() const{return muted;}
};
}
""")
    (tmp_path / "dsps_fir.h").write_text("""
#define ESP_OK 0
struct fir_f32_t{float *c,*d;int n,pos;};
inline int dsps_fir_init_f32(fir_f32_t*f,float*c,float*d,int n){
 *f={c,d,n,0};for(int i=0;i<n;++i)d[i]=0;return 0;
}
#ifdef CONFIG_IDF_TARGET_ESP32P4
inline int dsps_fir_f32_ansi(fir_f32_t*f,const float*x,float*y,int n){
#else
inline int dsps_fir_f32_aes3(fir_f32_t*f,const float*x,float*y,int n){
#endif
 while(n--){f->d[f->pos]=*x++;f->pos=(f->pos+1)%f->n;
 float sum=0;for(int j=0;j<f->n;++j)sum+=f->c[j]*f->d[(f->pos+j)%f->n];*y++=sum;}
 return 0;
}
""")
    (tmp_path / "dsps_biquad.h").write_text("""
#ifdef CONFIG_IDF_TARGET_ESP32P4
inline int dsps_biquad_f32_ansi(const float*x,float*y,int n,float*c,float*w){
#else
inline int dsps_biquad_f32(const float*x,float*y,int n,float*c,float*w){
#endif
 while(n--){float d=*x++-c[3]*w[0]-c[4]*w[1];*y++=c[0]*d+c[1]*w[0]+c[2]*w[1];
 w[1]=w[0];w[0]=d;}return 0;
}
""")


@pytest.mark.parametrize("target", ["ESP32S3", "ESP32P4"])
def test_dsp_contract_and_reference_gate(tmp_path, target):
    write_dsp_headers(tmp_path, target)
    source = tmp_path / "test.cpp"
    source.write_text("""
#include "wake_filter.h"
#include <cassert>
using namespace esphome;
int main(){
 microphone::Microphone listener,original;
 esp_audio_stack::WakeFilter f;
 float weights[208]={};
 weights[48]=.5f;weights[96+52]=.25f;
 f.configure(&listener,&original,weights,12,37.5);
 assert(f.owns(&listener)&&!f.owns(&original)&&!f.muted());
 original.muted=true;assert(f.muted());original.muted=false;
 listener.muted=true;assert(f.muted());listener.muted=false;
 listener.running=false;assert(f.muted());listener.running=true;
 int16_t a[256]={},b[256]={},r[256]={};
 assert(!f.process(a,b,r,256));
 for(int i=0;i<256;i++){b[i]=(i*199%403)*4;r[i]=(i*113%777)*4;a[i]=b[i]/2+r[i]/4;}
 assert(!f.process(a,b,r,256));
 auto *out=f.process(a,b,r,256);assert(out);
 for(int i=0;i<256;i++)assert(std::abs(out[i])<=1);
 a[12]+=5000;out=f.process(a,b,r,256);
 assert(out && std::abs(out[12+47])>5000);
 assert(!f.process(a,b,r,128));assert(!f.process(a,b,r,256));
 assert(!f.process(a,b,nullptr,256));assert(!f.process(a,b,r,256));
 std::memset(r,0,sizeof(r));
 for(int i=0;i<21;i++)assert(f.process(a,b,r,256));
 assert(!f.process(a,b,r,256));
 int16_t p[512],q[512],ref[512],normal[512],observed[512];
 for(int i=0;i<512;++i){p[i]=a[i%256];q[i]=b[i%256];ref[i]=2000;normal[i]=i-500;}
 int written=0;
 auto emit=[&](const int16_t *data,size_t bytes){
   assert(bytes==512 && written<=256);
   std::memcpy(observed+written,data,bytes);written+=256;
 };
 assert(!f.process_period(p,q,ref,511,normal,emit)&&written==0);
 assert(f.process_period(p,q,ref,512,normal,emit)&&written==512);
 assert(std::memcmp(observed,normal,512)==0);
 f.reset();
 assert(!f.process(p,q,ref,256,normal));
 auto *second=f.process(p+256,q+256,ref+256,256,normal+256);
 assert(second && std::memcmp(observed+256,second,512)==0);
}
""")
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(tmp_path),
            "-I",
            str(DSP),
            str(source),
            "-o",
            str(tmp_path / "test"),
        ],
        check=True,
    )
    subprocess.run([str(tmp_path / "test")], check=True)


def test_calibration_checks_capture_pairs_and_writes_only_coefficients(tmp_path):
    import json

    np = pytest.importorskip("numpy")
    from tools.capture_audio import CaptureWriter, POINTS
    from tools.calibrate_wake_filter import read_capture

    frames = 32000
    rng = np.random.default_rng(42)
    b, r = rng.normal(size=(2, frames)) * 1200
    a = 0.6 * np.roll(b, 3) - 0.25 * np.roll(r, 19)
    writer = CaptureWriter(tmp_path)
    for i in range(0, frames, 256):
        for name, signal in [
            ("processor_input", np.column_stack((a, b))),
            ("reference", r[:, None]),
        ]:
            chunk = signal[i : i + 256].astype("<i2")
            writer.record(
                dict(
                    v=1,
                    point=POINTS.index(name),
                    seq=i // 256,
                    position=i,
                    timestamp_us=i * 1000000 // 16000,
                    generation=10,
                    rate=16000,
                    frames=len(chunk),
                    channels=chunk.shape[1],
                    bits=16,
                    dropped=0,
                    bytes=chunk.nbytes,
                ),
                chunk.tobytes(),
            )
    writer.close(complete=True)
    command = [
        sys.executable,
        str(ROOT / "tools/calibrate_wake_filter.py"),
        str(tmp_path),
        "--slots",
        "2",
        "0",
        "1",
        "--mic-gain-db",
        "12",
        "--reference-gain-db",
        "37.5",
    ]
    model = json.loads(subprocess.check_output(command))
    assert set(model) == {"slots", "mic_gain_db", "reference_gain_db", "weights"}
    assert model["slots"] == [2, 0, 1] and len(model["weights"]) == 208
    assert model["weights"][45] == pytest.approx(0.6, abs=0.01)
    assert model["weights"][129] == pytest.approx(-0.25, abs=0.01)
    from tools.calibrate_wake_filter import residual_spectrum, microphone_balance

    assert microphone_balance(read_capture(tmp_path)) == pytest.approx(0.65, abs=0.015)
    leakage = residual_spectrum(read_capture(tmp_path), model["weights"])
    assert len(leakage) == 129 and all(0 <= v <= 100 for v in leakage)
    with pytest.raises(ValueError, match="208"):
        residual_spectrum(read_capture(tmp_path), model["weights"][:-1])
    path = tmp_path / "manifest.json"
    meta = json.loads(path.read_text())
    meta["records"][-1]["timestamp_us"] += 10000
    path.write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        read_capture(tmp_path)


@pytest.mark.parametrize(
    "variant, error",
    [
        ("default", None),
        ("filtered", None),
        ("spectrum", None),
        ("tracking", None),
        ("auto", None),
        ("auto_seed", None),
        ("auto_aec", None),
        ("auto_afe_average", None),
        ("auto_primary", None),
        ("auto_single", "dual TDM slot order"),
        ("auto_wrong_port", "dedicated 48 kHz"),
        ("auto_missing_guard", "can_calibrate"),
        ("auto_missing_spectrum", "initial_profile requires"),
        ("boost_without_bins", "residual spectrum"),
        ("bad_bins", "residual spectrum"),
        ("boost_without_spectrum", "max_gain requires"),
        ("gain_out_of_range", "at most 32"),
        ("swapped", "slot order"),
        ("self", "ordinary microphone"),
        ("wrong_gain", "reference_pga"),
        ("bad_weights", "coefficients"),
        ("test_input", "planar audio"),
    ],
)
def test_microphone_binding(tmp_path, variant, error):
    import yaml

    text = (
        (ROOT / "examples/04-dual-mic-downmix.yaml")
        .read_text()
        .split("\nesp_audio_capture:\n")[0]
    )
    doc = yaml.safe_load(
        text.replace("!secret wifi_ssid", "test-network").replace(
            "!secret wifi_password", "test-password"
        )
    )
    doc["esphome"]["build_path"] = str(tmp_path / "build")
    doc["external_components"] = [
        {
            "source": str(ROOT / "esphome/components"),
            "components": ["esp_audio_stack", "esp_afe"],
        }
    ]
    if variant in ("auto_aec", "auto_primary", "auto_single"):
        doc["external_components"][0]["components"] = ["esp_audio_stack", "esp_aec"]
        if variant != "auto_aec":
            doc["esp_audio_stack"]["mic_mix"] = "passthrough"
        if variant == "auto_single":
            doc["esp_audio_stack"]["tdm_mic_slots"] = [0]
    else:
        del doc["esp_aec"]
        average = variant == "auto_afe_average"
        doc["esp_afe"] = {"id": "processor", "mic_num": 1 if average else 2, "se_enabled": not average}
        doc["esp_audio_stack"]["mic_mix"] = "average" if average else "passthrough"
    if variant != "default":
        profile = {
            "source": "focused" if variant == "self" else "mic",
            "calibration": {
                "weights": [0.0 if variant == "bad_weights" else 0.1] * 208,
                "slots": [2, 0, 1] if variant == "swapped" else [0, 2, 1],
                "mic_gain_db": 12,
                "reference_gain_db": 37.5,
            },
        }
        if variant in ("spectrum", "boost_without_spectrum", "gain_out_of_range"):
            profile["max_gain"] = 33 if variant == "gain_out_of_range" else 32
        if variant in ("tracking", "boost_without_bins"):
            profile["calibration"]["mic_balance"] = 0.7
        if variant in ("spectrum", "tracking", "bad_bins"):
            profile["calibration"]["residual"] = [
                0.0 if variant == "bad_bins" else 0.001
            ] * 129
        if variant.startswith("auto"):
            if variant in ("auto_seed", "auto_missing_spectrum"):
                profile["initial_profile"] = profile["calibration"]
                if variant == "auto_seed":
                    profile["initial_profile"].update(
                        residual=[0.001] * 129, mic_balance=0.75
                    )
            profile.update(
                calibration="automatic",
                speaker="output" if variant == "auto_wrong_port" else "probe_input",
            )
            if variant != "auto_missing_guard":
                profile["can_calibrate"] = "return true;"
            doc["speaker"].append(
                {
                    "platform": "mixer",
                    "id": "mix",
                    "output_speaker": "output",
                    "source_speakers": [
                        {
                            "id": "probe_input",
                            "sample_rate": 48000,
                            "bits_per_sample": 16,
                            "num_channels": 1,
                        },
                        {
                            "id": "other_input",
                            "sample_rate": 48000,
                            "bits_per_sample": 16,
                            "num_channels": 1,
                        },
                    ],
                }
            )
        doc["microphone"].append(
            {"platform": "esp_audio_stack", "id": "focused", "wake_filter": profile}
        )
    if variant == "wrong_gain":
        del doc["number"][0]["reference_pga"]
    if variant == "test_input":
        doc["esp_audio_stack"]["enable_test_input"] = True
    device = tmp_path / "device.yaml"
    device.write_text(yaml.safe_dump(doc, sort_keys=False))
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "compile", "--only-generate", str(device)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if error:
        assert result.returncode and error in result.stdout + result.stderr, (
            result.stdout + result.stderr
        )
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        main = (tmp_path / "build/src/main.cpp").read_text()
        deps = yaml.safe_load((tmp_path / "build/src/idf_component.yml").read_text())["dependencies"]
        if variant == "default":
            assert "espressif/esp-dsp" not in deps
        else:
            assert deps["espressif/esp-dsp"]["version"] == "1.8.2"
        auto = variant.startswith("auto")
        assert ("audio_bus->set_wake_filter(" in main) == (variant != "default")
        assert ("->set_residual_profile(" in main) == (
            variant in ("spectrum", "tracking") or auto
        )
        assert ("->set_balance(" in main) == (variant in ("tracking", "auto_seed"))
        defines = (tmp_path / "build/src/esphome/core/defines.h").read_text()
        assert ("USE_ESP_AUDIO_STACK_WAKE_CALIBRATION" in defines) == auto
        assert ("->configure_calibration(" in main) == auto
        assert ("->configure_uncalibrated(" in main) == (variant in ("auto", "auto_aec", "auto_primary", "auto_afe_average"))
        assert ("->set_output_limit(32)" in main) == (variant == "spectrum")


@pytest.mark.parametrize("tracking", [False, True, "auto"])
def test_spectral_fallback_overlap_and_gain(tmp_path, tracking):
    """Independent real DFT with the packed DC/Nyquist layout from dl_fft."""
    (tmp_path / "esphome/core").mkdir(parents=True)
    (tmp_path / "esphome/core/defines.h").write_text(
        "#define USE_ESP_AUDIO_STACK_WAKE_SPECTRUM\n"
        + ("#define USE_ESP_AUDIO_STACK_WAKE_TRACKING\n" if tracking else "")
        + ("#define USE_ESP_AUDIO_STACK_WAKE_CALIBRATION\n" if tracking == "auto" else "")
    )
    (tmp_path / "esp_heap_caps.h").write_text("""
#include <cstdlib>
constexpr int MALLOC_CAP_SPIRAM=1,MALLOC_CAP_8BIT=2;
inline void *heap_caps_aligned_alloc(size_t a,size_t n,int){void *p=nullptr;return posix_memalign(&p,a,n)==0?p:nullptr;}
inline void heap_caps_free(void *p){free(p);}
""")
    (tmp_path / "dl_rfft.h").write_text("""
#include <complex>
#include <cassert>
constexpr int ESP_OK=0;
struct dl_fft_f32_t{};
bool fail_init=false,fail_run=false;
inline dl_fft_f32_t *dl_rfft_f32_init(int n,int){assert(n==256);return fail_init?nullptr:new dl_fft_f32_t;}
inline void dl_rfft_f32_deinit(dl_fft_f32_t *s){delete s;}
inline int dl_rfft_f32_run(dl_fft_f32_t*,float *x){
 if(fail_run)return -1;
 float out[256]{};
 for(int k=0;k<=128;k++){
 std::complex<double> z{};
 for(int t=0;t<256;t++)z+=double(x[t])*std::polar(1.,-2*M_PI*t*k/256.);
 if(k==128)out[1]=z.real();else{out[2*k]=z.real();if(k)out[2*k+1]=z.imag();}
 }
 std::copy_n(out,256,x);return 0;
}
inline int dl_irfft_f32_run(dl_fft_f32_t*,float *x){
 float out[256]{};
 for(int t=0;t<256;t++){
 double v=x[0]+((t%2)?-x[1]:x[1]);
 for(int k=1;k<128;k++)v+=2*(std::complex<double>(x[2*k],x[2*k+1])*std::polar(1.,2*M_PI*t*k/256.)).real();
 out[t]=v/256.;
 }
 std::copy_n(out,256,x);return 0;
}
""")
    source = tmp_path / "spectral.cpp"
    source.write_text("""
#include "wake_residual.h"
using esphome::esp_audio_stack::WakeResidual;
int main(){
 esphome::esp_audio_stack::WakeLevel level;
 float weak[3]={10,-20,32}, strong[3]={-32768,32767,5000};int16_t block[3];
 level.convert(weak,block,3,true);assert(block[2]==32);
 level.set_limit(32);level.convert(weak,block,3,true);assert(block[2]==1024);
 level.convert(strong,block,3,true);
 assert(block[0]==-24576 && block[1]>24570 && block[1]<24576);
 level.convert(weak,block,3,true);assert(block[2]>=24 && block[2]<=25);
 level.reset();level.convert(weak,block,3,false);assert(block[2]==256);
 float profile[129]{};
 fail_init=true;assert(!WakeResidual::create(profile));fail_init=false;
 auto *s=WakeResidual::create(profile);
 assert(s);int16_t mic[256]{},out[256]{};
 s->clear();
 for(int j=0;j<256;j++)s->frame[j]=float(j%2?-9000:12000);
 assert(s->render(mic,out));
 assert(std::abs(out[0])<2 && std::abs(out[128]-12000)<4);
 std::fill_n(s->frame,256,0.f);assert(s->render(mic,out));
 assert(std::abs(out[0]-12000)<4 && std::abs(out[1]+9000)<4);
 assert(std::abs(out[255])<4);
 s->clear();std::fill_n(profile,129,1.f);
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
 s->set_leakage(profile);
#endif
 std::fill_n(mic,256,10000);
 // render consumes the input in place. Supply a fresh constant block each hop pair.
 for(int i=0;i<3;i++){std::fill_n(s->frame,256,10000.f);assert(s->render(mic,out));}
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
 assert(out[192]>1100 && out[192]<1300);
 // Same tone power and leakage at 1 and 5 kHz. A new measurement
 // replaces the old one; repeated installs never attenuate it twice.
 auto tone=[&](int bin){
   s->clear();s->set_leakage(profile);
   for(int j=0;j<256;j++){
     mic[j]=int16_t(10000*std::sin(2*M_PI*bin*j/256));
     s->frame[j]=float(mic[j]);
   }
   assert(s->render(mic,out));
   double sum=0;
   for(int j=128;j<256;++j)sum+=double(out[j])*out[j];
   return sum;
 };
 const auto low=tone(16), high=tone(80);
 assert(high>low && tone(16)==low && tone(80)==high);
 assert(profile[16]==1.f && profile[80]==1.f);
#else
 assert(out[192]>1800 && out[192]<2400);
#endif
#ifdef USE_ESP_AUDIO_STACK_WAKE_TRACKING
 int16_t left[256],right[256],reference[256]{};
 std::fill_n(left,256,2000);std::fill_n(right,256,1000);
 s->clear();s->track(left,right,reference,1.f);
 assert(s->scale(255)==1.f);
 s->track(left,right,right,1.f);
 assert(s->scale(0)==1.f && std::abs(s->scale(255)-.9f)<.001f);
 s->clear();s->track(right,left,right,1.f);
 assert(std::abs(s->scale(255)-1.1f)<.001f);
 s->clear();assert(s->scale(255)==1.f);
 // With a coherent delayed sinusoid, the previous spectrum predicts the echo.
 std::fill_n(profile,129,0.f);
#ifdef USE_ESP_AUDIO_STACK_WAKE_CALIBRATION
 s->set_leakage(profile);
#endif
 for(int j=0;j<256;j++)mic[j]=int16_t(12000*std::sin(2*M_PI*16*j/256));
 // The first window is only half full. Check both the initial transient
 // and convergence after 64 hops (0.92^64 leaves under 0.5% initial weight).
 for(int i=0;i<32;++i){
   for(int j=0;j<256;j++)s->frame[j]=.20f*mic[(j+256-47)%256];
   assert(s->render(mic,out));
 }
 for(int j=0;j<256;++j)assert(std::abs(out[j])<50);
#endif
 fail_run=true;assert(!s->render(mic,out));
 WakeResidual::destroy(s);
}
""")
    executable = tmp_path / "spectral"
    subprocess.run(
        [
            "g++",
            "-std=c++20",
            "-O2",
            "-I",
            str(tmp_path),
            "-I",
            str(DSP),
            str(source),
            "-o",
            str(executable),
        ],
        check=True,
    )
    subprocess.run([str(executable)], check=True)
