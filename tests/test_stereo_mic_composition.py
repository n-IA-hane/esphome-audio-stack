"""Native code generation for codec-free I2S microphone delivery choices."""
from pathlib import Path
import json
import os
import subprocess
import sys

import pytest
from esphome import yaml_util

ROOT = Path(__file__).resolve().parents[1]


FIRMWARE_CASES = (
    '04-dual-mic-downmix', '05-stereo-i2s-downmix',
    '06-dual-mic-afe-bss', '07-stereo-i2s-afe-bss',
    's3-aecnet1', 'p4-aecnet1', 'p4-engineering-sample',
)


@pytest.mark.parametrize('example', FIRMWARE_CASES)
def test_optional_firmware_ci_loads_the_exact_checkout(tmp_path, example):
    """Execute the workflow's native local-source validation, without compiling."""
    workflow = yaml_util.load_yaml(ROOT / '.github/workflows/ci.yml')
    job = workflow['jobs']['optional-audio-firmware']
    assert sorted(job['strategy']['matrix']['example']) == sorted(FIRMWARE_CASES)
    step = next(step for step in job['steps']
        if step.get('name') == 'Prepare the selected example from the checked-out source')
    script = step['run'].split("python - <<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
    environment = {**os.environ, 'GITHUB_WORKSPACE': str(ROOT), 'EXAMPLE': example,
        'GITHUB_SHA': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
        'RUNNER_TEMP': str(tmp_path), 'GITHUB_ENV': str(tmp_path / 'environment')}
    if example.startswith('p4-'):
        template = ROOT / 'tests/components/esp_afe/test.esp32-p4-gmf-idf.yaml'
    else:
        stem = '06-dual-mic-afe-bss' if example == 's3-aecnet1' else example
        template = ROOT / 'examples' / (stem + '.yaml')
    original = template.read_bytes()
    result = subprocess.run([sys.executable, '-c', script], cwd=ROOT,
        env=environment, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert template.read_bytes() == original
    source = json.loads((ROOT / 'test-results/optional-audio-source.json').read_text())
    assert source['head'] == environment['GITHUB_SHA']
    assert source['example'] == str(template.relative_to(ROOT))
    for name, loaded in source['loaded_components'].items():
        assert Path(loaded['path']) == ROOT / 'esphome/components' / name / '__init__.py'
    path = (tmp_path / 'environment').read_text().strip().removeprefix('CI_CONFIGURATION=')
    configuration = yaml_util.load_yaml(Path(path))
    afe = configuration.get('esp_afe', {})
    assert bool(afe.get('aecnet1')) == example.endswith('-aecnet1')
    if example.endswith('-aecnet1'):
        assert afe['type'] == 'far_field' and afe['mic_num'] == 2
        assert afe['mic_spacing_mm'] == (44 if example == 's3-aecnet1' else 50)
    if example.startswith('p4-'):
        board = 'esp32-p4-evboard' if example == 'p4-engineering-sample' else 'esp32-p4_r3-evboard'
        assert configuration['esp32']['board'] == board
    assert configuration['external_components'][0]['source'] == {
        'type': 'local', 'path': str(ROOT / 'esphome/components')}


@pytest.mark.parametrize('backend,mix', [('aec', 'average'), ('afe', 'average'), ('afe', 'passthrough'), ('raw', 'average')])
@pytest.mark.parametrize('split_bus', [False, True])
def test_codec_free_stereo_delivery_composes_with_existing_bus_owner(tmp_path, backend, mix, split_bus):
    config = tmp_path / 'device.yaml'
    text = (ROOT / 'examples/05-stereo-i2s-downmix.yaml').read_text()
    config.write_text(text.replace('!secret wifi_ssid', 'fixture-network')
                     .replace('!secret wifi_password', 'fixture-password'))
    document = yaml_util.load_yaml(config)
    document['esphome']['build_path'] = str(tmp_path / 'build')
    document['external_components'][0]['source'] = str(ROOT / 'esphome/components')
    document['wifi'] = {'ssid': 'fixture-network', 'password': 'fixture-password'}
    stack = document['esp_audio_stack']
    stack['mic_mix'] = mix
    if backend != 'aec':
        document.pop('esp_aec')
        document['external_components'][0]['components'].remove('esp_aec')
    if backend == 'afe':
        document['external_components'][0]['components'].append('esp_afe')
        document['esp_afe'] = {'id': 'processor', 'mic_num': 2 if mix == 'passthrough' else 1,
                               'se_enabled': mix == 'passthrough', 'agc_enabled': False,
                               'feed_buf_in_psram': split_bus}
    elif backend == 'raw':
        stack.pop('processor_id')
    if split_bus:
        stack['rx_bus'] = {'i2s_num': 0, 'i2s_bclk_pin': stack.pop('i2s_bclk_pin'),
                           'i2s_lrclk_pin': stack.pop('i2s_lrclk_pin'),
                           'i2s_din_pin': stack.pop('i2s_din_pin')}
        stack['tx_bus'] = {'i2s_num': 1, 'i2s_bclk_pin': 10, 'i2s_lrclk_pin': 11,
                           'i2s_dout_pin': stack.pop('i2s_dout_pin')}
    config.write_text(yaml_util.dump(document))
    result = subprocess.run([sys.executable, '-m', 'esphome', 'compile', '--only-generate', str(config)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    defines = (tmp_path / 'build/src/esphome/core/defines.h').read_text()
    assert '#define USE_ESP_AUDIO_STACK_STD_DUAL_MIC' in defines
    assert ('#define USE_ESP_AUDIO_STACK_MIC_DOWNMIX' in defines) is (mix == 'average')
    assert ('#define USE_ESP_AUDIO_STACK_DUAL_BUS' in defines) is split_bus
    assert '#define USE_ESP_AUDIO_STACK_TDM_BUS' not in defines
    assert '#define USE_ESP_AUDIO_STACK_HARDWARE_CODEC' not in defines
    main = (tmp_path / 'build/src/main.cpp').read_text()
    assert ('esp_afe::EspAfe' in main) is (backend == 'afe')
    assert 'set_feed_buf_in_psram(' not in main


@pytest.mark.parametrize('filename,dual_bss,tdm', [
    ('04-dual-mic-downmix.yaml', False, True),
    ('05-stereo-i2s-downmix.yaml', False, False),
    ('06-dual-mic-afe-bss.yaml', True, True),
    ('07-stereo-i2s-afe-bss.yaml', True, False),
])
def test_complete_dual_mic_examples_keep_the_selected_processor_channels(
    tmp_path, filename, dual_bss, tdm
):
    """Load the distributed examples, not a fixture that swaps their backend."""
    config = tmp_path / 'device.yaml'
    config.write_text((ROOT / 'examples' / filename).read_text()
                      .replace('!secret wifi_ssid', 'fixture-network')
                      .replace('!secret wifi_password', 'fixture-password'))
    document = yaml_util.load_yaml(config)
    document['esphome']['build_path'] = str(tmp_path / 'build')
    document['external_components'][0]['source'] = str(ROOT / 'esphome/components')
    config.write_text(yaml_util.dump(document))
    result = subprocess.run(
        [sys.executable, '-m', 'esphome', 'compile', '--only-generate', str(config)],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    stack = document['esp_audio_stack']
    assert stack['sample_rate'] == 48000 and stack['output_sample_rate'] == 16000
    assert stack['mic_mix'] == ('passthrough' if dual_bss else 'average')
    if dual_bss:
        assert document['esp_afe']['mic_num'] == 2
        assert document['esp_afe']['se_enabled'] is True
        assert 'esp_aec' not in document
    else:
        assert 'esp_aec' in document and 'esp_afe' not in document
    defines = (tmp_path / 'build/src/esphome/core/defines.h').read_text()
    assert ('#define USE_ESP_AUDIO_STACK_MIC_DOWNMIX' in defines) is not dual_bss
    assert ('#define USE_ESP_AUDIO_STACK_TDM_BUS' in defines) is tdm
    assert ('#define USE_ESP_AUDIO_STACK_STD_DUAL_MIC' in defines) is not tdm
    assert ('esp_afe::EspAfe' in (tmp_path / 'build/src/main.cpp').read_text()) is dual_bss
