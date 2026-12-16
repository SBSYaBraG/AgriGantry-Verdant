/* Host register adapter. The timer register layouts and bit positions come from ST. */
#ifndef X1_TIMER_HOST_H
#define X1_TIMER_HOST_H
#include "stm32g474xx.h"
#undef TIM20
#undef RCC
extern TIM_TypeDef test_tim20;
extern RCC_TypeDef test_rcc;
extern GPIO_TypeDef test_port_e;
#define TIM20 (&test_tim20)
#define RCC (&test_rcc)
#define __HAL_RCC_TIM20_IS_CLK_ENABLED() ((RCC->APB2ENR & RCC_APB2ENR_TIM20EN) != 0U)
#define SET_BIT(r, b) ((r) |= (b))
#define CLEAR_BIT(r, b) ((r) &= ~(b))
#define STEP_X_GPIO_Port (&test_port_e)
#define DIR_X_GPIO_Port (&test_port_e)
#define STEP_X_Pin (1U << 3)
#define DIR_X_Pin (1U << 2)
enum { GPIO_PIN_RESET, GPIO_PIN_SET };
enum { GPIO_MODE_OUTPUT_PP = 1, GPIO_MODE_AF_PP = 2, GPIO_PULLDOWN = 2,
       GPIO_SPEED_FREQ_LOW = 0, GPIO_AF6_TIM20 = 6 };
typedef struct {unsigned Pin, Mode, Pull, Speed, Alternate;} GPIO_InitTypeDef;
unsigned HAL_RCC_GetPCLK2Freq(void);
uint32_t HAL_GetTick(void);
void HAL_GPIO_Init(GPIO_TypeDef *p, const GPIO_InitTypeDef *cfg);
void HAL_GPIO_WritePin(GPIO_TypeDef *p, unsigned pin, unsigned level);
#endif
