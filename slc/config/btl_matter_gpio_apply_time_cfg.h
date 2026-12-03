#ifndef BTL_MATTER_GPIO_APPLY_TIME_CFG_H
#define BTL_MATTER_GPIO_APPLY_TIME_CFG_H

// GPIO for WPK logic analyzer CH1 during OTA apply (bootloader dwell time).
// Default: PD2 on BRD1019A / BRD4407A WPK EXP (see Matter Rainier boot-metrics Confluence).
// Requires sl_hal_gpio.h to be included first (provides SL_GPIO_PORT_x).

// <<< Use Configuration Wizard in Context Menu >>>

// <h> Matter bootloader OTA apply-time GPIO

// <o BTL_MATTER_GPIO_APPLY_TIME_PORT> GPIO port
// <SL_GPIO_PORT_A=> Port A
// <SL_GPIO_PORT_B=> Port B
// <SL_GPIO_PORT_C=> Port C
// <SL_GPIO_PORT_D=> Port D
// <i> Default: SL_GPIO_PORT_D
#define BTL_MATTER_GPIO_APPLY_TIME_PORT     SL_GPIO_PORT_D

// <o BTL_MATTER_GPIO_APPLY_TIME_PIN> GPIO pin number <0-15>
// <i> Default: 2
#define BTL_MATTER_GPIO_APPLY_TIME_PIN      2

// </h>

// <<< end of configuration section >>>

#endif // BTL_MATTER_GPIO_APPLY_TIME_CFG_H
