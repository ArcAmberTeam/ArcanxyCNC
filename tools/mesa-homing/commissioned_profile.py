"""Stage the pinned HOMEMOD with a narrowly scoped five-axis search profile."""

REVISION = "zhulong-xyz-v5-20261026"


def _replace_once(text, anchor, value):
    if text.count(anchor) != 1:
        raise ValueError("Pinned HOMEMOD no longer matches the commissioned profile adapter")
    return text.replace(anchor, value)


def prepare_profile(module_work, vendor):
    # Only adapt the disposable copy after verifying the complete upstream snapshot.
    original = (vendor / "homing/src/homing.c").read_text()
    component = module_work / "zhulong_homing.comp"
    source = _replace_once(
        original, "    hal_float_t *home_backoff_vel;",
        "    hal_bit_t *orbit_fixture;\n    hal_float_t *home_backoff_vel;",
    )
    source = _replace_once(
        source, "        *(addr->home_backoff_vel) = 2.0;",
        """        *(addr->home_backoff_vel) = 2.0;
        if (njoints == 5 && jno == 2) {
            retval = hal_pin_bit_newf(HAL_IN, &addr->orbit_fixture, id,
                                      "joint.%d.orbit-50-fixture", jno);
            if (retval) return retval;
            *addr->orbit_fixture = 0;
        }""",
    )
    # No arbitrary higher search speed. Require the exact reviewed Z profile,
    # positive approach and matching XY sequence. Keep all upstream abort checks.
    old = "fabs(H[joint_num].home_search_vel) <= (joint_num == 2 ? 5.0 : 15.0)"
    source = _replace_once(source, old, """(joint_num == 2 && all_joints == 5 &&
                          *joint_home_data->jhd[2].orbit_fixture)
                        ? (((H[2].home_search_vel == 3.5 && joint->vel_limit == 5.0) ||
                            (H[2].home_search_vel == 10.0 && joint->vel_limit == 10.0)) &&
                           H[2].home_latch_vel == 0.5 &&
                           H[2].home_offset == 5.0 && H[2].home_sequence == 1 &&
                           H[2].home_final_vel == 2.0 && H[2].home_backoff_vel == 2.0 &&
                           H[0].home_sequence == 2 && H[1].home_sequence == 2 &&
                           H[0].home_search_vel == -10.0 && H[1].home_search_vel == -10.0 &&
                           joint->acc_limit == 500.0 &&
                           joint->min_pos_limit == -40.0 && joint->max_pos_limit == 0.0)
                        : """ + old)
    # prepare.py inlines homing.c. Compile and exercise exactly the same source.
    component.write_text(_replace_once(component.read_text(), original, source))
    (module_work / "homing.c").write_text(source)
