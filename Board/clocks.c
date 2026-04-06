// Clocks

#include "tea.h"
#include "gpio.h"
#include "printers.h"
#include "cli.h"
#include "project_defs.h"
#include "tim.h"
#include <time.h>
#include <stdlib.h>

void over_due() { /* incCtr(overDueTea); */ }

// must translate to local timer scale; UTC seconds to DELTA seconds; 1 if same clock
void set_delta_alarm(Long t) {
	LL_TIM_SetAutoReload(TIM2, t - 1);  // count to t ticks
	LL_TIM_SetCounter(TIM2, 0);  // reset counter
	LL_TIM_EnableCounter(TIM2);  // start — stops automatically at ARR in one-pulse mode
}	

void delta_alarm() { LL_TIM_ClearFlag_UPDATE(TIM2);  now(*alarmEvent); }

Long get_ticks() { return LL_TIM_GetCounter(TIM5); } // 100 us ticks

void show_timer() {
	print("  ticks/S:");
	printDec(ONE_SECOND);
	print("  Timer:");
	dotnb(8, 8, TIM2->CNT, 16);
	print("  UTC:");
    struct tm *utc_tm;
    char time_str[100];
	time_t now = get_utc();
	printDec(now);
	// 2. Convert time_t to a UTC struct tm
    // gmtime returns a pointer to a static struct, so it is not thread-safe.
    // Use gmtime_r (POSIX) for thread-safe applications.
    utc_tm = gmtime(&now);
    if (utc_tm == NULL) {
        print("\n gmtime failed ");
        return;
    }
    // 3. Format the struct tm into a string
    strftime(time_str, sizeof(time_str), " %Y-%m-%d %H:%M:%S ", utc_tm);
    print(time_str);
}

void micro_sleep() { __WFI(); }

#define set_pin(pin) LL_GPIO_SetOutputPin(pin##_GPIO_Port, pin##_Pin)
#define reset_pin(pin) LL_GPIO_ResetOutputPin(pin##_GPIO_Port, pin##_Pin)

#define gron() set_pin(LD2)
#define groff() reset_pin(LD2)

static void blink_leds() {
	Long t;
	static enum {GREEN1,SPACE1,GREEN2,SPACE2} color = SPACE2;
	switch (color) {
	case GREEN1:  		gron();		color = SPACE1; t=5;	break;
	case SPACE1:		groff();	color = GREEN2; t=200;	break;
	case GREEN2:  		gron();		color = SPACE2; t=5;	break;
	case SPACE2:		groff();	color = GREEN1; t=780;	break;
	}
	after(msec(t), blink_leds);
}

// compare times over an interval: sysTicks();
void init_clocks() {
	// start a 32 bit counter based on processor frequency
	CoreDebug->DEMCR |= CoreDebug_DEMCR_TRCENA_Msk;
	DWT->CYCCNT = 0;
	DWT->CTRL |= DWT_CTRL_CYCCNTENA_Msk;

	SysTick->CTRL  = 0;                   /* Disable SysTick — timebase is now TIM5 */

	never(alarmEvent);
	LL_TIM_SetOnePulseMode(TIM2, LL_TIM_ONEPULSEMODE_SINGLE);
	LL_TIM_EnableIT_UPDATE(TIM2);
	LL_TIM_EnableCounter(TIM5);
	later(blink_leds);
	namedAction(blink_leds);
}
