/***************************************************************************//**
 * @file
 * @brief GPIO timing markers for Matter OTA bootloader apply-time tests.
 *
 * The stock Series 3 bootloader is not modified. Instead the linker wraps two
 * functions that btl_main.c calls from other translation units
 * (see toolchain_settings in matter_bootloader_gpio_apply_time.slcc):
 *
 *   - btl_init()               : first call in main() -> GPIO driven high
 *   - reset_resetWithReason()  : every bootloader exit  -> GPIO driven low
 *                                (including BOOTLOADER_RESET_REASON_GO)
 *
 * The high pulse therefore spans the bootloader dwell time (OTA image apply).
 ******************************************************************************/

#include <stdbool.h>
#include <stdint.h>

#include "em_device.h"
#include "sl_hal_gpio.h"

#include "btl_matter_gpio_apply_time_cfg.h"

int32_t __real_btl_init(void);
int32_t __wrap_btl_init(void);
void __real_reset_resetWithReason(uint16_t resetReason);
void __wrap_reset_resetWithReason(uint16_t resetReason);

static const sl_gpio_t s_apply_time_gpio = {
  .port = BTL_MATTER_GPIO_APPLY_TIME_PORT,
  .pin = BTL_MATTER_GPIO_APPLY_TIME_PIN
};

int32_t __wrap_btl_init(void)
{
  // Enable GPIO clock (same as btl_gpio_activation_s3.c)
  CMU->CLKEN0_SET = CMU_CLKEN0_GPIO;
  sl_hal_gpio_set_pin_mode(&s_apply_time_gpio, SL_GPIO_MODE_PUSH_PULL, true);

  return __real_btl_init();
}

void __wrap_reset_resetWithReason(uint16_t resetReason)
{
  sl_hal_gpio_set_pin_mode(&s_apply_time_gpio, SL_GPIO_MODE_PUSH_PULL, false);

  __real_reset_resetWithReason(resetReason);
}
