// From https://github.com/n-IA-hane/esphome-audio-stack
// If my work has helped you, please consider a donation.
// Your support helps me maintain this project and build new ones.
// https://github.com/sponsors/n-IA-hane

#include "esphome/core/defines.h"

#if defined(USE_ESP32) && defined(USE_ESP_AUDIO_STACK_HARDWARE_CODEC)

#include "codec_dev_backend.h"
#include <cmath>

#include <audio_codec_ctrl_if.h>
#include <audio_codec_data_if.h>
#include <audio_codec_if.h>
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES7210
#include <es7210_adc.h>
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8311
#include <es8311_codec.h>
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8374
#include <es8374_codec.h>
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8388
#include <es8388_codec.h>
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8389
#include <es8389_codec.h>
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
#include <aw88298_dac.h>
#include <vector>
#endif
#include <esp_codec_dev_types.h>
#include <freertos/FreeRTOS.h>

#ifdef USE_I2C
#include <driver/i2c_master.h>
#include "esphome/components/i2c/i2c_bus.h"
#endif
#include "esphome/core/log.h"

#include <cmath>
#include <cstdlib>
#include <cstring>

namespace esphome::esp_audio_stack {

static const char *const TAG = "i2s_codec_dev";

namespace {

#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
// The vendor GPIO callbacks have no context argument. Positive virtual IDs
// route each codec's reset operations to its ESPHome pin (including expanders).
// ID zero is reserved because the AW88298 driver skips reset_pin <= 0.
static std::vector<GPIOPin *> codec_reset_pins;

static GPIOPin *codec_reset_pin(int16_t id) {
  if (id <= 0 || static_cast<size_t>(id) > codec_reset_pins.size())
    return nullptr;
  return codec_reset_pins[id - 1];
}

static int16_t register_codec_reset_pin(GPIOPin *pin) {
  for (size_t i = 0; i < codec_reset_pins.size(); ++i) {
    if (codec_reset_pins[i] == nullptr) {
      codec_reset_pins[i] = pin;
      return static_cast<int16_t>(i + 1);
    }
  }
  if (codec_reset_pins.size() >= INT16_MAX)
    return -1;
  codec_reset_pins.push_back(pin);
  return static_cast<int16_t>(codec_reset_pins.size());
}

static int codec_gpio_setup(int16_t id, audio_gpio_dir_t dir, audio_gpio_mode_t mode) {
  auto *pin = codec_reset_pin(id);
  if (pin == nullptr || dir != AUDIO_GPIO_DIR_OUT || mode != AUDIO_GPIO_MODE_FLOAT)
    return ESP_CODEC_DEV_INVALID_ARG;
  // Preserve the output mode and inversion validated by ESPHome's pin schema.
  pin->setup();
  return ESP_CODEC_DEV_OK;
}

static int codec_gpio_set(int16_t id, bool high) {
  auto *pin = codec_reset_pin(id);
  if (pin == nullptr)
    return ESP_CODEC_DEV_INVALID_ARG;
  pin->digital_write(high);
  return ESP_CODEC_DEV_OK;
}

static bool codec_gpio_get(int16_t id) {
  auto *pin = codec_reset_pin(id);
  return pin != nullptr && pin->digital_read();
}

static const audio_codec_gpio_if_t codec_gpio_if = {
    .setup = codec_gpio_setup,
    .set = codec_gpio_set,
    .get = codec_gpio_get,
    .add_isr = nullptr,
    .remove_isr = nullptr,
};
#endif

#ifdef USE_I2C
struct EsphomeI2cCtrl {
  audio_codec_ctrl_if_t base;
  i2c::InternalI2CBus *bus;
  uint8_t address;
  bool open;
};

static int ctrl_open(const audio_codec_ctrl_if_t *ctrl, void *cfg, int cfg_size) {
  (void) cfg;
  (void) cfg_size;
  if (ctrl == nullptr) {
    return ESP_CODEC_DEV_INVALID_ARG;
  }
  auto *self = reinterpret_cast<EsphomeI2cCtrl *>(const_cast<audio_codec_ctrl_if_t *>(ctrl));
  self->open = self->bus != nullptr;
  return self->open ? ESP_CODEC_DEV_OK : ESP_CODEC_DEV_INVALID_ARG;
}

static bool ctrl_is_open(const audio_codec_ctrl_if_t *ctrl) {
  if (ctrl == nullptr) {
    return false;
  }
  auto *self = reinterpret_cast<EsphomeI2cCtrl *>(const_cast<audio_codec_ctrl_if_t *>(ctrl));
  return self->open;
}

static bool encode_reg(int reg, int reg_len, uint8_t *out) {
  if (out == nullptr || reg_len < 1 || reg_len > 2) {
    return false;
  }
  if (reg_len == 2) {
    out[0] = static_cast<uint8_t>((reg >> 8) & 0xFF);
    out[1] = static_cast<uint8_t>(reg & 0xFF);
  } else {
    out[0] = static_cast<uint8_t>(reg & 0xFF);
  }
  return true;
}

static int ctrl_read_reg(const audio_codec_ctrl_if_t *ctrl, int reg, int reg_len, void *data, int data_len) {
  if (ctrl == nullptr || data == nullptr || data_len <= 0) {
    return ESP_CODEC_DEV_INVALID_ARG;
  }
  auto *self = reinterpret_cast<EsphomeI2cCtrl *>(const_cast<audio_codec_ctrl_if_t *>(ctrl));
  if (!self->open || self->bus == nullptr) {
    return ESP_CODEC_DEV_WRONG_STATE;
  }
  uint8_t reg_buf[2]{};
  if (!encode_reg(reg, reg_len, reg_buf)) {
    return ESP_CODEC_DEV_INVALID_ARG;
  }
  auto result = self->bus->write_readv(self->address, reg_buf, reg_len, static_cast<uint8_t *>(data), data_len);
  return result == i2c::NO_ERROR ? ESP_CODEC_DEV_OK : ESP_CODEC_DEV_READ_FAIL;
}

static int ctrl_write_reg(const audio_codec_ctrl_if_t *ctrl, int reg, int reg_len, void *data, int data_len) {
  if (ctrl == nullptr || data == nullptr || data_len < 0) {
    return ESP_CODEC_DEV_INVALID_ARG;
  }
  auto *self = reinterpret_cast<EsphomeI2cCtrl *>(const_cast<audio_codec_ctrl_if_t *>(ctrl));
  if (!self->open || self->bus == nullptr) {
    return ESP_CODEC_DEV_WRONG_STATE;
  }
  if (reg_len < 1 || reg_len > 2 || data_len > 8) {
    return ESP_CODEC_DEV_NOT_SUPPORT;
  }
  uint8_t write_buf[10]{};
  if (!encode_reg(reg, reg_len, write_buf)) {
    return ESP_CODEC_DEV_INVALID_ARG;
  }
  memcpy(write_buf + reg_len, data, data_len);
  auto result = self->bus->write_readv(self->address, write_buf, reg_len + data_len, nullptr, 0);
  return result == i2c::NO_ERROR ? ESP_CODEC_DEV_OK : ESP_CODEC_DEV_WRITE_FAIL;
}

static int ctrl_get_info(const audio_codec_ctrl_if_t *ctrl, audio_codec_ctrl_info_t *info) {
  if (ctrl == nullptr || info == nullptr) {
    return ESP_CODEC_DEV_INVALID_ARG;
  }
  const auto *self = reinterpret_cast<const EsphomeI2cCtrl *>(ctrl);
  if (self->bus == nullptr) {
    return ESP_CODEC_DEV_WRONG_STATE;
  }
  info->type = AUDIO_CODEC_CTRL_I2C;
  // codec_dev identifies I2C controls by the 8-bit write address; ESPHome
  // transactions use the 7-bit address stored in this adapter.
  info->i2c.addr = static_cast<uint16_t>(self->address) << 1;
  i2c_master_bus_handle_t bus = nullptr;
  if (i2c_master_get_bus_handle(static_cast<i2c_port_num_t>(self->bus->get_port()), &bus) != ESP_OK) {
    return ESP_CODEC_DEV_WRONG_STATE;
  }
  info->i2c.bus_handle = bus;
  return ESP_CODEC_DEV_OK;
}

static int ctrl_close(const audio_codec_ctrl_if_t *ctrl) {
  if (ctrl == nullptr) {
    return ESP_CODEC_DEV_INVALID_ARG;
  }
  auto *self = reinterpret_cast<EsphomeI2cCtrl *>(const_cast<audio_codec_ctrl_if_t *>(ctrl));
  self->open = false;
  return ESP_CODEC_DEV_OK;
}
#endif  // USE_I2C

}  // namespace

CodecDevBackend::~CodecDevBackend() { this->teardown(); }

const audio_codec_ctrl_if_t *CodecDevBackend::new_i2c_ctrl_(uint8_t address) {
#ifdef USE_I2C
  if (this->i2c_bus_ == nullptr) {
    ESP_LOGE(TAG, "Codec I2C bus is not configured");
    return nullptr;
  }
  auto *ctrl = static_cast<EsphomeI2cCtrl *>(calloc(1, sizeof(EsphomeI2cCtrl)));
  if (ctrl == nullptr) {
    return nullptr;
  }
  ctrl->base.open = ctrl_open;
  ctrl->base.is_open = ctrl_is_open;
  ctrl->base.read_reg = ctrl_read_reg;
  ctrl->base.write_reg = ctrl_write_reg;
  ctrl->base.get_info = ctrl_get_info;
  ctrl->base.close = ctrl_close;
  ctrl->bus = this->i2c_bus_;
  ctrl->address = address;
  // Espressif's audio_codec_new_i2c_ctrl() returns an already-open control
  // interface; ES7210/ES8311 constructors check that before creating codecs.
  ctrl->open = true;
  return &ctrl->base;
#else
  (void) address;
  ESP_LOGE(TAG, "Codec I2C support is not compiled in");
  return nullptr;
#endif
}

esp_codec_dev_sample_info_t CodecDevBackend::make_sample_info_(const SampleConfig &config) {
  return {
      .bits_per_sample = config.bits_per_sample,
      .channel = config.channels,
      .channel_mask = config.channel_mask,
      .sample_rate = config.sample_rate,
      .mclk_multiple = static_cast<int>(config.mclk_multiple),
  };
}

const char *CodecDevBackend::codec_kind_name_(CodecKind kind) {
  switch (kind) {
    case CodecKind::ES8311:
      return "ES8311";
    case CodecKind::ES8388:
      return "ES8388";
    case CodecKind::ES8374:
      return "ES8374";
    case CodecKind::ES8389:
      return "ES8389";
    case CodecKind::AW88298:
      return "AW88298";
    default:
      return "none";
  }
}

const char *CodecDevBackend::input_codec_name() const {
  if (this->es7210_.enabled) {
    return "ES7210";
  }
  if (this->input_codec_.enabled) {
    return codec_kind_name_(this->input_codec_.kind);
  }
  return "none";
}

const char *CodecDevBackend::output_codec_name() const {
  return this->output_codec_.enabled ? codec_kind_name_(this->output_codec_.kind) : "none";
}

const audio_codec_if_t *CodecDevBackend::new_generic_codec_(const GenericCodecConfig &config,
                                                          const audio_codec_ctrl_if_t **ctrl) {
  if (!config.enabled || ctrl == nullptr) {
    return nullptr;
  }
  *ctrl = this->new_i2c_ctrl_(config.address);
  if (*ctrl == nullptr) {
    return nullptr;
  }
  switch (config.kind) {
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8311
    case CodecKind::ES8311: {
      es8311_codec_cfg_t cfg = {};
      cfg.ctrl_if = *ctrl;
      cfg.gpio_if = nullptr;
      cfg.pa_cfg.pa_pin = -1;
      cfg.pa_cfg.hw_gain.pa_gain = config.pa_gain_db;
      cfg.sys_cfg.is_master = false;
      cfg.sys_cfg.no_mclk = !config.use_mclk;
      cfg.dac_cfg.ref_enable = !config.no_dac_ref;
      return es8311_codec_new(&cfg);
    }
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8388
    case CodecKind::ES8388: {
      es8388_codec_cfg_t cfg = {};
      cfg.ctrl_if = *ctrl;
      cfg.gpio_if = nullptr;
      cfg.pa_cfg.pa_pin = -1;
      cfg.sys_cfg.is_master = false;
      return es8388_codec_new(&cfg);
    }
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8374
    case CodecKind::ES8374: {
      es8374_codec_cfg_t cfg = {};
      cfg.ctrl_if = *ctrl;
      cfg.gpio_if = nullptr;
      cfg.pa_cfg.pa_pin = -1;
      cfg.sys_cfg.is_master = false;
      return es8374_codec_new(&cfg);
    }
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES8389
    case CodecKind::ES8389: {
      es8389_codec_cfg_t cfg = {};
      cfg.ctrl_if = *ctrl;
      cfg.gpio_if = nullptr;
      cfg.pa_cfg.pa_pin = -1;
      cfg.sys_cfg.is_master = false;
      cfg.sys_cfg.no_mclk = !config.use_mclk;
      cfg.adc_cfg.digital_mic = false;
      cfg.dac_cfg.ref_enable = !config.no_dac_ref;
      return es8389_codec_new(&cfg);
    }
#endif
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
    case CodecKind::AW88298: {
      aw88298_codec_cfg_t cfg = {};
      cfg.ctrl_if = *ctrl;
      cfg.gpio_if = nullptr;
      cfg.pa_cfg.pa_pin = -1;
      cfg.reset_cfg.reset_pin = -1;
      cfg.reset_cfg.reset_active_low = true;
      if (this->aw88298_reset_pin_ != nullptr) {
        this->aw88298_reset_id_ = register_codec_reset_pin(this->aw88298_reset_pin_);
        if (this->aw88298_reset_id_ < 0) {
          ESP_LOGE(TAG, "Failed to register AW88298 reset pin");
          return nullptr;
        }
        cfg.gpio_if = &codec_gpio_if;
        cfg.reset_cfg.reset_pin = this->aw88298_reset_id_;
      }
      cfg.pa_cfg.hw_gain.pa_gain = config.pa_gain_db;
      cfg.pa_cfg.hw_gain.pa_voltage = config.pa_voltage;
      cfg.pa_cfg.hw_gain.codec_dac_voltage = config.codec_dac_voltage;
      return aw88298_codec_new(&cfg);
    }
#endif
    default:
      ESP_LOGE(TAG, "Unsupported codec kind: %u", static_cast<unsigned>(config.kind));
      return nullptr;
  }
}

bool CodecDevBackend::setup(uint8_t tx_i2s_port, uint8_t rx_i2s_port, i2s_chan_handle_t tx_handle,
                            i2s_chan_handle_t rx_handle, i2s_clock_src_t clk_src) {
  this->teardown();

#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
  const bool shared_i2s_data = tx_i2s_port == rx_i2s_port;
  if (shared_i2s_data) {
    audio_codec_i2s_cfg_t i2s_cfg = {
        .port = tx_i2s_port,
        .rx_handle = rx_handle,
        .tx_handle = tx_handle,
        .clk_src = static_cast<int>(clk_src),
    };
    this->tx_data_if_ = audio_codec_new_i2s_data(&i2s_cfg);
    if (this->tx_data_if_ == nullptr) {
      ESP_LOGE(TAG, "Failed to create shared esp_codec_dev I2S data interface");
      return false;
    }
    this->rx_data_if_ = this->tx_data_if_;
  } else {
    if (rx_handle != nullptr) {
      audio_codec_i2s_cfg_t rx_i2s_cfg = {
          .port = rx_i2s_port,
          .rx_handle = rx_handle,
          .tx_handle = nullptr,
          .clk_src = static_cast<int>(clk_src),
      };
      this->rx_data_if_ = audio_codec_new_i2s_data(&rx_i2s_cfg);
      if (this->rx_data_if_ == nullptr) {
        ESP_LOGE(TAG, "Failed to create RX esp_codec_dev I2S data interface");
        return false;
      }
    }
    if (tx_handle != nullptr) {
      audio_codec_i2s_cfg_t tx_i2s_cfg = {
          .port = tx_i2s_port,
          .rx_handle = nullptr,
          .tx_handle = tx_handle,
          .clk_src = static_cast<int>(clk_src),
      };
      this->tx_data_if_ = audio_codec_new_i2s_data(&tx_i2s_cfg);
      if (this->tx_data_if_ == nullptr) {
        ESP_LOGE(TAG, "Failed to create TX esp_codec_dev I2S data interface");
        return false;
      }
    }
  }
#else
  audio_codec_i2s_cfg_t i2s_cfg = {
      .port = tx_i2s_port,
      .rx_handle = rx_handle,
      .tx_handle = tx_handle,
      .clk_src = static_cast<int>(clk_src),
  };
  this->data_if_ = audio_codec_new_i2s_data(&i2s_cfg);
  if (this->data_if_ == nullptr) {
    ESP_LOGE(TAG, "Failed to create esp_codec_dev I2S data interface");
    return false;
  }
#endif

  if (rx_handle != nullptr && this->es7210_.enabled) {
#ifdef USE_ESP_AUDIO_STACK_CODEC_ES7210
    this->es7210_ctrl_ = this->new_i2c_ctrl_(this->es7210_.address);
    if (this->es7210_ctrl_ == nullptr) {
      return false;
    }
    es7210_codec_cfg_t cfg = {};
    cfg.ctrl_if = this->es7210_ctrl_;
    cfg.sys_cfg.is_master = false;
    // v2 declares enabled ADCs through labels. Preserve the configured ADC
    // mask independently of the slots subsequently selected for DMA.
    size_t offset = 0;
    for (uint8_t channel = 0; channel < 4; ++channel) {
      if (channel != 0) this->es7210_adc_labels_[offset++] = ',';
      const char *label = (this->es7210_.mic_selected & (1U << channel)) ? "FC" : "NA";
      memcpy(this->es7210_adc_labels_ + offset, label, 2);
      offset += 2;
    }
    this->es7210_adc_labels_[offset] = '\0';
    cfg.adc_cfg.label = this->es7210_adc_labels_;
    this->rx_codec_if_ = es7210_codec_new(&cfg);
    if (this->rx_codec_if_ == nullptr) {
      ESP_LOGE(TAG, "Failed to create ES7210 codec interface");
      return false;
    }
#else
    ESP_LOGE(TAG, "ES7210 codec support was not compiled in");
    return false;
#endif
  } else if (rx_handle != nullptr && this->input_codec_.enabled) {
    this->rx_codec_if_ = this->new_generic_codec_(this->input_codec_, &this->input_codec_ctrl_);
    if (this->rx_codec_if_ == nullptr) {
      ESP_LOGE(TAG, "Failed to create %s ADC codec interface", this->input_codec_name());
      return false;
    }
  }

  if (tx_handle != nullptr && this->output_codec_.enabled) {
    this->tx_codec_if_ =
        this->new_generic_codec_(this->output_codec_, &this->output_codec_ctrl_);
    if (this->tx_codec_if_ == nullptr) {
      ESP_LOGE(TAG, "Failed to create %s DAC codec interface", this->output_codec_name());
      return false;
    }
  }

  if (rx_handle != nullptr) {
    esp_codec_dev_cfg_t rx_cfg = {
        .dev_type = ESP_CODEC_DEV_TYPE_IN,
        .codec_if = this->rx_codec_if_,
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
        .data_if = this->rx_data_if_,
#else
        .data_if = this->data_if_,
#endif
    };
    this->rx_dev_ = esp_codec_dev_new(&rx_cfg);
    if (this->rx_dev_ == nullptr) {
      ESP_LOGE(TAG, "Failed to create esp_codec_dev RX device");
      return false;
    }
  }

  if (tx_handle != nullptr) {
    esp_codec_dev_cfg_t tx_cfg = {
        .dev_type = ESP_CODEC_DEV_TYPE_OUT,
        .codec_if = this->tx_codec_if_,
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
        .data_if = this->tx_data_if_,
#else
        .data_if = this->data_if_,
#endif
    };
    this->tx_dev_ = esp_codec_dev_new(&tx_cfg);
    if (this->tx_dev_ == nullptr) {
      ESP_LOGE(TAG, "Failed to create esp_codec_dev TX device");
      return false;
    }
  }

  this->prepared_ = true;
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
  ESP_LOGI(TAG, "esp_codec_dev backend ready (rx_codec=%s, tx_codec=%s, data_if=%s)", this->input_codec_name(),
           this->output_codec_name(), shared_i2s_data ? "shared" : "split");
#else
  ESP_LOGI(TAG, "esp_codec_dev backend ready (rx_codec=%s, tx_codec=%s)", this->input_codec_name(),
           this->output_codec_name());
#endif
  return true;
}

bool CodecDevBackend::make_tx_sample_info_(const SampleConfig &config, esp_codec_dev_sample_info_t &fs) {
  fs = make_sample_info_(config);
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
  const auto *data_if = this->tx_data_if_;
#else
  const auto *data_if = this->data_if_;
#endif
  esp_codec_dev_i2s_mode_t input_mode{}, output_mode{};
  if (data_if == nullptr || data_if->get_mode == nullptr ||
      data_if->get_mode(data_if, &input_mode, &output_mode) != ESP_CODEC_DEV_OK) return false;
  if (output_mode != ESP_CODEC_DEV_I2S_MODE_TDM_PHILIPS || this->tx_codec_if_ == nullptr) return true;

  // YAML selects a physical slot. CodecDev 2 TX selects a logical codec
  // channel instead; use the codec's own map rather than a board-specific order.
  const auto &hw = this->tx_codec_if_->hw_base;
  const esp_codec_dev_device_map_info_t *maps = nullptr;
  int count = 0;
  if (hw.get_order_list == nullptr) {
    // Amplifiers such as the AW88298 expose no channel-order table. CodecDev
    // then performs no software remap, so physical TDM slots map 1:1 onto
    // logical channels and the configured mask already selects the right slot.
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
    if (this->output_codec_.enabled && this->output_codec_.kind == CodecKind::AW88298) {
      ESP_LOGW(TAG, "Output codec %s has no TDM channel map; keeping slot mask 0x%x", this->output_codec_name(),
               static_cast<unsigned>(fs.channel_mask));
      return fs.channel_mask != 0;
    }
#endif
    return false;
  }
  const int order_ret = hw.get_order_list(&hw, &maps, &count);
  if (order_ret != ESP_CODEC_DEV_OK) {
    ESP_LOGE(TAG, "Cannot query the %s TDM channel map (ret=0x%x)", this->output_codec_name(), order_ret);
    return false;
  }
  for (int i = 0; i < count; ++i) {
    if (maps[i].mode != output_mode || maps[i].channels != config.channels) continue;
    uint16_t logical_mask = 0;
    for (uint8_t slot = 0; slot < config.channels; ++slot) {
      if ((config.channel_mask & (1U << slot)) == 0) continue;
      const uint8_t channel = (maps[i].map.value >> (4U * slot)) & 0x0fU;
      if (channel == 0 || channel > ESP_CODEC_DEV_MAX_MAP_CHANNELS) return false;
      logical_mask |= 1U << (channel - 1U);
    }
    fs.channel_mask = logical_mask;
    return logical_mask != 0;
  }
  ESP_LOGE(TAG, "Output codec has no mapping for the configured TDM frame");
  return false;
}

bool CodecDevBackend::read_layout_(esp_codec_dev_type_t direction, const SampleConfig &requested,
                                 StreamLayout &layout) {
  const bool output = direction == ESP_CODEC_DEV_TYPE_OUT;
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
  const auto *data_if = output ? this->tx_data_if_ : this->rx_data_if_;
#else
  const auto *data_if = this->data_if_;
#endif
  const auto dev = output ? this->tx_dev_ : this->rx_dev_;
  layout = {};
  if (data_if == nullptr || data_if->get_bus_info == nullptr ||
      data_if->get_bus_info(data_if, direction, &layout.bus) != ESP_CODEC_DEV_OK) {
    ESP_LOGE(TAG, "Cannot query effective %s codec layout", output ? "TX" : "RX");
    return false;
  }
  // AW88298 implements the codec control and stream open APIs, but its
  // esp_codec_dev adapter does not expose a channel-order/data-layout map.
  // The bus layout is still authoritative for the standard I2S path, so do
  // not reject an otherwise successful open just because this optional
  // diagnostic query returns ESP_ERR_NOT_SUPPORTED (0x106).
  const int layout_ret = esp_codec_dev_get_data_layout(dev, &layout.memory);
  if (layout_ret != ESP_CODEC_DEV_OK) {
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
    if (output && this->output_codec_.enabled && this->output_codec_.kind == CodecKind::AW88298 &&
        layout_ret == ESP_CODEC_DEV_NOT_SUPPORT) {
      ESP_LOGW(TAG, "TX codec does not provide a data layout map; continuing with bus layout");
    } else
#endif
    {
      ESP_LOGE(TAG, "Cannot query effective %s codec layout (ret=%d)", output ? "TX" : "RX", layout_ret);
      return false;
    }
  }
  if (layout.bus.sample_rate != requested.sample_rate || layout.bus.data_bit != requested.bits_per_sample) {
    ESP_LOGE(TAG, "%s codec format differs from requested audio format", output ? "TX" : "RX");
    return false;
  }
  if (layout.bus.mode == ESP_CODEC_DEV_I2S_MODE_TDM_PHILIPS &&
      (layout.bus.total_slot != requested.channels || layout.bus.slot_mask != requested.channel_mask)) {
    ESP_LOGE(TAG, "%s codec changed the configured TDM slot layout", output ? "TX" : "RX");
    return false;
  }
  layout.valid = true;
  ESP_LOGI(TAG, "%s layout: rate=%u slots=%u data=%u slot=%u mask=0x%x memory=0x%08lx",
           output ? "TX" : "RX", (unsigned) layout.bus.sample_rate, (unsigned) layout.bus.total_slot,
           (unsigned) layout.bus.data_bit, (unsigned) layout.bus.slot_bit, (unsigned) layout.bus.slot_mask,
           (unsigned long) layout.memory.value);
  return true;
}

bool CodecDevBackend::tx_dma_layout_matches(const SampleConfig &requested) const {
  const auto &layout = this->tx_layout_;
  if (!layout.valid || layout.bus.total_slot != requested.channels ||
      layout.bus.slot_mask != requested.channel_mask || layout.bus.total_slot == 0 ||
      layout.bus.total_slot > ESP_CODEC_DEV_MAX_MAP_CHANNELS) return false;
  // get_data_layout describes the application's memory, potentially before a
  // CodecDev software remap. Derive the actual DMA order independently from
  // the public codec order table and the negotiated physical slot mask.
  uint32_t device_order = 0x87654321U;
  if (this->tx_codec_if_ != nullptr && this->tx_codec_if_->hw_base.get_order_list != nullptr) {
    const auto &hw = this->tx_codec_if_->hw_base;
    const esp_codec_dev_device_map_info_t *maps = nullptr;
    int count = 0;
    if (hw.get_order_list(&hw, &maps, &count) != ESP_CODEC_DEV_OK || maps == nullptr) return false;
    bool found = false;
    for (int i = 0; i < count; ++i) {
      if (maps[i].mode == layout.bus.mode && maps[i].channels == layout.bus.total_slot) {
        device_order = maps[i].map.value;
        found = true;
        break;
      }
    }
    if (!found) return false;
  } else if (layout.bus.mode == ESP_CODEC_DEV_I2S_MODE_TDM_PHILIPS && this->tx_codec_if_ != nullptr) {
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
    // AW88298 performs no software remap; retain strict handling for other codecs.
    return this->output_codec_.enabled && this->output_codec_.kind == CodecKind::AW88298;
#else
    return false;
#endif
  }
  uint32_t dma_order = 0;
  uint8_t selected = 0;
  for (uint8_t slot = 0; slot < layout.bus.total_slot; ++slot) {
    if ((layout.bus.slot_mask & (1U << slot)) == 0) continue;
    const uint32_t channel = (device_order >> (4U * slot)) & 0x0fU;
    if (channel == 0 || channel > ESP_CODEC_DEV_MAX_MAP_CHANNELS) return false;
    dma_order |= channel << (4U * selected++);
  }
  return dma_order != 0 && dma_order == layout.memory.value;
}

bool CodecDevBackend::open(const SampleConfig *tx_config, const SampleConfig *rx_config) {
  if (!this->prepared_) {
    return false;
  }
  if (this->open_) {
    return true;
  }
  // A failed data shutdown in esp_codec_dev 2.0.0-rc2 blocks reopening.
  // Finish it before either side can reconfigure the shared I2S bus.
  if (this->rx_needs_close_ || this->tx_needs_close_) {
    this->close();
    if (this->rx_needs_close_ || this->tx_needs_close_) return false;
  }

  // Match Espressif's TDM codec-dev tests: bring up playback first, then record,
  // so the TX side has configured the shared clock before RX starts consuming it.
  if (this->tx_dev_ != nullptr && tx_config != nullptr) {
    esp_codec_dev_sample_info_t fs{};
    if (!this->make_tx_sample_info_(*tx_config, fs)) return false;
    // Even a failed open may need a final close after a partial rollback.
    this->tx_needs_close_ = true;
    int ret = esp_codec_dev_open(this->tx_dev_, &fs);
    if (ret != ESP_CODEC_DEV_OK) {
      ESP_LOGE(TAG, "Failed to open TX codec device: %d", ret);
      this->close();
      return false;
    }

    this->apply_output_volume_curve_();
  }
  if (this->rx_dev_ != nullptr && rx_config != nullptr) {
    auto fs = make_sample_info_(*rx_config);
    this->rx_needs_close_ = true;
    int ret = esp_codec_dev_open(this->rx_dev_, &fs);
    if (ret != ESP_CODEC_DEV_OK) {
      ESP_LOGE(TAG, "Failed to open RX codec device: %d", ret);
      this->close();
      return false;
    }
    if (this->es7210_.enabled) {
      bool gains_ok = this->set_input_gain(this->es7210_.input_gain_db, true);
      if (this->es7210_.has_ref_channel_gain) {
        gains_ok = this->set_input_channel_gain(this->es7210_.ref_channel, this->es7210_.ref_channel_gain_db, true) && gains_ok;
      }
      if (!gains_ok) {
        this->close();
        return false;
      }
    } else if (this->input_codec_.enabled) {
      if (!this->set_input_gain(this->input_codec_.input_gain_db, true)) {
        this->close();
        return false;
      }
    }
  }
  if ((tx_config != nullptr && this->tx_dev_ != nullptr &&
       !this->read_layout_(ESP_CODEC_DEV_TYPE_OUT, *tx_config, this->tx_layout_)) ||
      (rx_config != nullptr && this->rx_dev_ != nullptr &&
       !this->read_layout_(ESP_CODEC_DEV_TYPE_IN, *rx_config, this->rx_layout_)) ||
      (tx_config != nullptr && this->tx_dev_ != nullptr && !this->tx_dma_layout_matches(*tx_config))) {
    ESP_LOGE(TAG, "Codec stream layout does not match the requested audio format");
    this->close();
    return false;
  }
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
  if (!this->apply_aw88298_tdm_framing_(this->tx_layout_)) {
    this->close();
    return false;
  }
#endif
  this->open_ = true;
  return true;
}

#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
// esp_codec_dev's AW88298 driver only programs the word length (I2SCTRL
// I2SFS[7:6]) and the sample rate; I2SBCK[5:4] stays at 32*fs, i.e. a two-slot
// frame. The ES7210 forces a four-slot TDM bus, so the amplifier has to be moved
// to the matching frame length before playback can lock onto the same frame.
bool CodecDevBackend::apply_aw88298_tdm_framing_(const StreamLayout &layout) {
  static constexpr int I2SCTRL_REG = 0x06;    // AW88298 I2SCTRL
  static constexpr int I2SBCK_MASK = 0x0030;  // I2SCTRL[5:4]: frame length
  if (!this->output_codec_.enabled || this->output_codec_.kind != CodecKind::AW88298 ||
      layout.bus.mode != ESP_CODEC_DEV_I2S_MODE_TDM_PHILIPS || this->tx_codec_if_ == nullptr) {
    return true;
  }
  const auto &hw = this->tx_codec_if_->hw_base;
  if (hw.get_reg == nullptr || hw.set_reg == nullptr) {
    ESP_LOGE(TAG, "AW88298 driver does not expose register access");
    return false;
  }
  const unsigned frame_bits = static_cast<unsigned>(layout.bus.total_slot) * layout.bus.slot_bit;
  int bck_mode;
  switch (frame_bits) {
    case 32:
      bck_mode = 0x0;  // 32 * fs
      break;
    case 48:
      bck_mode = 0x1;  // 48 * fs
      break;
    case 64:
      bck_mode = 0x2;  // 64 * fs
      break;
    default:
      ESP_LOGE(TAG, "AW88298 cannot frame %u bits (slots=%u slot_bits=%u)", frame_bits,
               static_cast<unsigned>(layout.bus.total_slot), static_cast<unsigned>(layout.bus.slot_bit));
      return false;
  }
  int i2sctrl = 0;
  if (hw.get_reg(&hw, I2SCTRL_REG, &i2sctrl) != ESP_CODEC_DEV_OK) {
    ESP_LOGE(TAG, "Failed to read AW88298 I2SCTRL");
    return false;
  }
  const int updated = (i2sctrl & ~I2SBCK_MASK) | (bck_mode << 4);
  if (updated == i2sctrl) {
    return true;
  }
  if (hw.set_reg(&hw, I2SCTRL_REG, updated) != ESP_CODEC_DEV_OK) {
    ESP_LOGE(TAG, "Failed to configure the AW88298 TDM frame length");
    return false;
  }
  ESP_LOGI(TAG, "AW88298 TDM frame length: I2SCTRL 0x%04x -> 0x%04x (%u * fs)", i2sctrl, updated, frame_bits);
  return true;
}
#endif

void CodecDevBackend::close() {
  this->rx_layout_ = {};
  this->tx_layout_ = {};
  if (this->rx_needs_close_) {
    this->rx_needs_close_ = esp_codec_dev_close(this->rx_dev_) != ESP_CODEC_DEV_OK;
    if (this->rx_needs_close_) ESP_LOGW(TAG, "RX codec shutdown incomplete");
  }
  if (this->tx_needs_close_) {
    this->tx_needs_close_ = esp_codec_dev_close(this->tx_dev_) != ESP_CODEC_DEV_OK;
    if (this->tx_needs_close_) ESP_LOGW(TAG, "TX codec shutdown incomplete");
  }
  this->open_ = false;
}

bool CodecDevBackend::read(void *data, size_t len) {
  if (this->rx_dev_ == nullptr || data == nullptr || len == 0) {
    return false;
  }
  const int ret = esp_codec_dev_read(this->rx_dev_, data, static_cast<int>(len));
  if (ret != ESP_CODEC_DEV_OK) {
    return false;
  }
  return true;
}

void CodecDevBackend::set_output_volume(float volume) {
  if (this->tx_dev_ == nullptr) {
    return;
  }
  if (!(volume > 0.0f)) {
    volume = 0.0f;
  } else if (volume > 1.0f) {
    volume = 1.0f;
  }
  esp_codec_dev_set_out_vol(this->tx_dev_, static_cast<int>(volume * 100.0f + 0.5f));
}

void CodecDevBackend::set_output_volume_curve(float min_db) {
  if (!std::isfinite(min_db)) {
    return;
  }
  if (min_db < -96.0f)
    min_db = -96.0f;
  if (min_db > 0.0f)
    min_db = 0.0f;
  this->output_volume_min_db_ = min_db;
  this->output_volume_curve_configured_ = true;
  this->apply_output_volume_curve_();
}

void CodecDevBackend::apply_output_volume_curve_() {
  if (!this->output_volume_curve_configured_ || this->tx_dev_ == nullptr || !this->output_codec_.enabled) {
    return;
  }
  esp_codec_dev_vol_map_t vol_map[2] = {
      {.vol = 1, .db_value = this->output_volume_min_db_},
      {.vol = 100, .db_value = 0.0f},
  };
  esp_codec_dev_vol_curve_t curve = {
      .vol_map = vol_map,
      .count = 2,
  };
  const int ret = esp_codec_dev_set_vol_curve(this->tx_dev_, &curve);
  if (ret != ESP_CODEC_DEV_OK) {
    ESP_LOGW(TAG, "Failed to set codec output volume curve: %d", ret);
  }
}

void CodecDevBackend::set_output_mute(bool mute) {
  if (this->tx_dev_ != nullptr) {
    esp_codec_dev_set_out_mute(this->tx_dev_, mute);
  }
}

float CodecDevBackend::normalize_input_gain(float gain_db) const {
  if (!std::isfinite(gain_db) || gain_db < 0 || gain_db > 37.5f) return NAN;
  if (this->es7210_.enabled) {
    const float db = gain_db + 0.5f;
    if (db < 33.0f) return static_cast<int>(db / 3.0f) * 3.0f;
    if (db < 34.5f) return 30.0f;
    if (db < 36.0f) return 34.5f;
    if (db < 37.0f) return 36.0f;
    return 37.5f;
  }
  // ES8311 input gain is ADC_SCALE, not its separate analog PGA. Accept old
  // preferences up to 37.5: the existing driver applied 36 dB to those values.
  if (this->input_codec_.kind == CodecKind::ES8311)
    return static_cast<int>(gain_db / 6.0f) * 6.0f;
  return gain_db;
}

void CodecDevBackend::set_es7210_config(const Es7210Config &config) {
  this->es7210_ = config;
  this->es7210_.input_gain_db = this->normalize_input_gain(config.input_gain_db);
  this->es7210_.ref_channel_gain_db = this->normalize_input_gain(config.ref_channel_gain_db);
}

void CodecDevBackend::set_input_codec_config(const GenericCodecConfig &config) {
  this->input_codec_ = config;
  this->input_codec_.input_gain_db = this->normalize_input_gain(config.input_gain_db);
}

bool CodecDevBackend::set_input_gain(float gain_db, bool opening) {
  gain_db = this->normalize_input_gain(gain_db);
  if (!std::isfinite(gain_db)) return false;
  if (!this->has_input_codec()) return false;
  if (this->rx_dev_ != nullptr && (this->open_ || opening)) {
    int result;
    if (this->es7210_.enabled && this->es7210_.has_ref_channel_gain) {
      const uint16_t microphones = this->es7210_.mic_selected &
          ~ESP_CODEC_DEV_MAKE_CHANNEL_MASK(this->es7210_.ref_channel);
      result = esp_codec_dev_set_in_channel_gain(this->rx_dev_, microphones, gain_db);
    } else {
      result = esp_codec_dev_set_in_gain(this->rx_dev_, gain_db);
    }
    if (result != ESP_CODEC_DEV_OK) return false;
  }
  if (this->es7210_.enabled) this->es7210_.input_gain_db = gain_db;
  else this->input_codec_.input_gain_db = gain_db;
  return true;
}

bool CodecDevBackend::set_input_channel_gain(uint8_t channel, float gain_db, bool opening) {
  gain_db = this->normalize_input_gain(gain_db);
  if (!std::isfinite(gain_db)) return false;
  if (!this->es7210_.enabled || !this->es7210_.has_ref_channel_gain || channel != this->es7210_.ref_channel)
    return false;
  if (this->rx_dev_ != nullptr && (this->open_ || opening)) {
    if (esp_codec_dev_set_in_channel_gain(this->rx_dev_, ESP_CODEC_DEV_MAKE_CHANNEL_MASK(channel), gain_db) != ESP_CODEC_DEV_OK)
      return false;
  }
  this->es7210_.ref_channel_gain_db = gain_db;
  return true;
}

#ifdef USE_ESP_AUDIO_STACK_HARDWARE_GAIN_CONTROL
CodecDevBackend::GainReadback CodecDevBackend::read_hardware_gains(bool diagnostics) {
  GainReadback result{NAN, NAN};
  if (!this->open_ || this->rx_dev_ == nullptr) return result;
  if (this->es7210_.enabled) {
    static constexpr float DB[] = {0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30, 33, 34.5f, 36, 37.5f};
    bool first = true, microphones_ok = true;
    for (uint8_t channel = 0; channel < 4; channel++) {
      if (!(this->es7210_.mic_selected & (1U << channel))) continue;
      int reg = 0;
      const bool read_ok = esp_codec_dev_read_reg(this->rx_dev_, 0x43 + channel, &reg) == ESP_CODEC_DEV_OK;
      const uint8_t code = reg & 0x0F;
      const float db = read_ok && code < 15 ? DB[code] : NAN;
#ifdef USE_ESP_AUDIO_STACK_GAIN_DIAGNOSTICS
      if (diagnostics) ESP_LOGI("audio_stack.gain", "ES7210 ch%u read_ok=%u reg=0x%02x gain=%.1f dB", channel, read_ok, reg, db);
#endif
      if (this->es7210_.has_ref_channel_gain && channel == this->es7210_.ref_channel) {
        result.reference = db;
      } else {
        if (!std::isfinite(db) || (!first && result.microphone != db)) microphones_ok = false;
        if (first) result.microphone = db;
        first = false;
      }
    }
    if (!microphones_ok) result.microphone = NAN;
  } else if (this->input_codec_.kind == CodecKind::ES8311) {
    int reg = 0;
    const bool ok = esp_codec_dev_read_reg(this->rx_dev_, 0x16, &reg) == ESP_CODEC_DEV_OK;
    if (ok) result.microphone = (reg & 7) * 6.0f;
#ifdef USE_ESP_AUDIO_STACK_GAIN_DIAGNOSTICS
    if (diagnostics) ESP_LOGI("audio_stack.gain", "ES8311 ADC_SCALE read_ok=%u reg=0x%02x gain=%.1f dB", ok, reg, result.microphone);
#endif
  }
  // Reopen may restore a read-back value only when the vendor setter can
  // reproduce it exactly. A partial failure must not invent a common gain.
  if (std::isfinite(result.microphone) && this->normalize_input_gain(result.microphone) == result.microphone) {
    if (this->es7210_.enabled) this->es7210_.input_gain_db = result.microphone;
    else this->input_codec_.input_gain_db = result.microphone;
  }
  if (std::isfinite(result.reference) && this->normalize_input_gain(result.reference) == result.reference)
    this->es7210_.ref_channel_gain_db = result.reference;
  (void) diagnostics;
  return result;
}
#endif

void CodecDevBackend::destroy_codecs_() {
  if (this->rx_codec_if_ != nullptr) {
    audio_codec_delete_codec_if(this->rx_codec_if_);
    this->rx_codec_if_ = nullptr;
  }
  if (this->tx_codec_if_ != nullptr) {
    audio_codec_delete_codec_if(this->tx_codec_if_);
    this->tx_codec_if_ = nullptr;
  }
#ifdef USE_ESP_AUDIO_STACK_CODEC_AW88298
  // The driver can still access reset during close, so release only after it.
  if (this->aw88298_reset_id_ > 0) {
    codec_reset_pins[this->aw88298_reset_id_ - 1] = nullptr;
    this->aw88298_reset_id_ = -1;
  }
#endif
  if (this->es7210_ctrl_ != nullptr) {
    audio_codec_delete_ctrl_if(this->es7210_ctrl_);
    this->es7210_ctrl_ = nullptr;
  }
  if (this->input_codec_ctrl_ != nullptr) {
    audio_codec_delete_ctrl_if(this->input_codec_ctrl_);
    this->input_codec_ctrl_ = nullptr;
  }
  if (this->output_codec_ctrl_ != nullptr) {
    audio_codec_delete_ctrl_if(this->output_codec_ctrl_);
    this->output_codec_ctrl_ = nullptr;
  }
}

void CodecDevBackend::teardown() {
  this->close();
  if (this->rx_dev_ != nullptr) {
    esp_codec_dev_delete(this->rx_dev_);
    this->rx_dev_ = nullptr;
  }
  if (this->tx_dev_ != nullptr) {
    esp_codec_dev_delete(this->tx_dev_);
    this->tx_dev_ = nullptr;
  }
  this->destroy_codecs_();
#ifdef USE_ESP_AUDIO_STACK_DUAL_BUS
  const audio_codec_data_if_t *rx_data_if = this->rx_data_if_;
  const audio_codec_data_if_t *tx_data_if = this->tx_data_if_;
  if (rx_data_if != nullptr) {
    audio_codec_delete_data_if(this->rx_data_if_);
    this->rx_data_if_ = nullptr;
  }
  if (tx_data_if != nullptr && tx_data_if != rx_data_if) {
    audio_codec_delete_data_if(this->tx_data_if_);
  }
  this->tx_data_if_ = nullptr;
#else
  if (this->data_if_ != nullptr) {
    audio_codec_delete_data_if(this->data_if_);
    this->data_if_ = nullptr;
  }
#endif
  this->prepared_ = false;
  this->open_ = false;
  this->rx_needs_close_ = false;
  this->tx_needs_close_ = false;
  this->rx_layout_ = {};
  this->tx_layout_ = {};
}

}  // namespace esphome::esp_audio_stack

#endif  // USE_ESP32 && USE_ESP_AUDIO_STACK_HARDWARE_CODEC
