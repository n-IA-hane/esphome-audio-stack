"""Contract checks for the optional S3 wake-word filter."""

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


def test_dsp_contract_and_reference_gate(tmp_path):
    # Host stand-ins use ESP-DSP's oldest-first FIR and biquad equations.
    for folder in ("esphome/core", "esphome/components/microphone"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "esphome/core/defines.h").write_text(
        "#define USE_ESP_AUDIO_STACK_WAKE_FILTER\n"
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
inline int dsps_fir_f32_aes3(fir_f32_t*f,const float*x,float*y,int n){
 while(n--){f->d[f->pos]=*x++;f->pos=(f->pos+1)%f->n;
 float sum=0;for(int j=0;j<f->n;++j)sum+=f->c[j]*f->d[(f->pos+j)%f->n];*y++=sum;}
 return 0;
}
""")
    (tmp_path / "dsps_biquad.h").write_text("""
inline int dsps_biquad_f32(const float*x,float*y,int n,float*c,float*w){
 while(n--){float d=*x++-c[3]*w[0]-c[4]*w[1];*y++=c[0]*d+c[1]*w[0]+c[2]*w[1];
 w[1]=w[0];w[0]=d;}return 0;
}
""")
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
    del doc["esp_aec"]
    doc["esp_afe"] = {"id": "processor", "mic_num": 2, "se_enabled": True}
    doc["esp_audio_stack"]["mic_mix"] = "passthrough"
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
        assert ("audio_bus->set_wake_filter(" in main) == (variant == "filtered")
