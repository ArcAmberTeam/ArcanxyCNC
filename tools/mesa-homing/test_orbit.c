/* Exercise only the public HOMEMOD API and HAL pins, with the pinned allocation seam. */
#define main upstream_harness_main
#include "test_homing.c"
#undef main

static hal_bit_t *fixture;

int __real_hal_pin_bit_newf(hal_pin_dir_t, hal_bit_t **, int, const char *, ...);
int __wrap_hal_pin_bit_newf(hal_pin_dir_t dir, hal_bit_t **pin, int id, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    int joint = va_arg(ap, int);
    va_end(ap);
    int rc = __real_hal_pin_bit_newf(dir, pin, id, fmt, joint);
    if (strstr(fmt, "orbit-50-fixture")) {
        assert(joint == 2 && dir == HAL_IN && !fixture);
        fixture = *pin;
    }
    return rc;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    const char *mode = argv[1];
    const double dt = 0.001;
    emcmot_joint_t plant[5] = {0};
    assert(homing_init(0, dt, 5, 0, plant) == 0);
    assert(fixture && !*fixture);
    *fixture = strcmp(mode, "disabled") != 0;
    for (int i = 0; i < 2; i++)
        set_joint_homing_params(i, -5, 0, 2, -10, -0.5, HOME_IGNORE_LIMITS, 2, 1);
    emcmot_joint_t *z = &plant[2];
    z->flag = EMCMOT_JOINT_ACTIVE_BIT;
    z->min_pos_limit = -40;
    z->max_pos_limit = 0;
    int slow = !strcmp(mode, "slow");
    double search = slow || !strcmp(mode, "mismatched-cap") ? 3.5 : 10;
    z->vel_limit = slow || !strcmp(mode, "mismatched-search") ? 5 : 10;
    z->acc_limit = z->free_tp.max_acc = !strcmp(mode, "accel") ? 100 : 500;
    double physical = -12;
    z->pos_cmd = z->pos_fb = z->free_tp.curr_pos = physical;
    set_joint_homing_params(2, 5, 0, 2, !strcmp(mode, "overspeed") ? 11 : search,
                            !strcmp(mode, "latch") ? 4 : 0.5, HOME_IGNORE_LIMITS, 1, 1);
    do_home_joint(2);
    int touches = 0, previous = 0, ticks, delay[5] = {0};
    double first = 0, second = 0, overrun = 0, retreat = -1, detected = 0;
    for (ticks = 0; ticks < 90000; ticks++) {
        int sw = delay[ticks % 5];
        delay[ticks % 5] = physical >= 0;
        if (sw && !previous) {
            if (!touches) detected = physical;
            touches++;
        }
        previous = sw;
        z->on_pos_limit = sw;
        *home_inputs[2] = sw;
        if (!strcmp(mode, "opposite") && ticks == 500) z->on_neg_limit = 1;
        if (!strcmp(mode, "cancel") && ticks == 500) do_cancel_homing(2);
        read_homing_in_pins(5);
        do_homing();
        write_homing_out_pins(5);
        if (*home_states[2] == 11 && retreat < 0) retreat = detected - physical;
        double before = z->free_tp.curr_pos;
        simple_tp_update(&z->free_tp, dt);
        double delta = z->free_tp.curr_pos - before;
        physical += delta;
        z->pos_cmd = z->pos_fb = z->free_tp.curr_pos;
        overrun = fmax(overrun, physical);
        if (*home_states[2] == 7) first = fmax(first, delta / dt);
        if (*home_states[2] == 12) second = fmax(second, delta / dt);
        if (ticks > 4 && get_home_is_idle(2) && !z->free_tp.active) break;
    }
    assert(ticks < 90000);
    if (!strcmp(mode, "normal") || slow) {
        assert(get_homed(2) && touches == 2);
        assert(fabs(first - search) < 1e-6 && fabs(second - 0.5) < 1e-6);
        assert(overrun < 0.5 && fabs(retreat - 5) < 0.01);
        assert(fabs(z->pos_fb) < 0.005 && fabs(physical + 5) < 0.01);
    } else {
        assert(!get_homed(2) && !z->free_tp.enable && touches == 0);
        if (strcmp(mode, "cancel") && strcmp(mode, "opposite")) assert(first == 0);
    }
    printf("Orbit 50 %s: first=%f second=%f overrun=%f passed\n", mode, first, second, overrun);
    return 0;
}
