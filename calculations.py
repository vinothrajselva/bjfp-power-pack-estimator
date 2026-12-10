import math


def calc_he_area(bore_dia_cm):
    if bore_dia_cm <= 0:
        return 0.0
    return round(math.pi * (bore_dia_cm ** 2) / 4, 4)


def calc_re_area(bore_dia_cm, rod_dia_cm):
    if bore_dia_cm <= 0:
        return 0.0
    return round(math.pi * ((bore_dia_cm ** 2) - (rod_dia_cm ** 2)) / 4, 4)


def calc_velocity(stroke_cm, time_sec):
    """Velocity in cm/min"""
    if time_sec <= 0:
        return 0.0
    return round((stroke_cm / time_sec) * 60, 4)


def calc_flow(area_cm2, velocity_cm_per_min):
    """Flow in lpm"""
    return round(area_cm2 * velocity_cm_per_min / 1000, 4)


def calc_area_ratio(he_area, re_area):
    if re_area <= 0:
        return 0.0
    return round(he_area / re_area, 4)


def calc_swept_volume(he_area, stroke_cm):
    """Swept volume in liters"""
    return round(he_area * stroke_cm / 1000, 4)


def calc_return_capacity(re_area, stroke_cm):
    """Return capacity in liters"""
    return round(re_area * stroke_cm / 1000, 4)


def calc_pressure_he(load_kg, angle_deg, he_area):
    """HE pressure in kg/cm2 using P = Load / (HE_Area * sin(angle))"""
    if angle_deg <= 0 or he_area <= 0 or load_kg <= 0:
        return 0.0
    angle_rad = math.radians(angle_deg)
    sin_val = math.sin(angle_rad)
    if sin_val <= 0:
        return 0.0
    return round(load_kg / (he_area * sin_val), 2)


def calc_pressure_re(load_kg, angle_deg, re_area):
    """RE pressure in kg/cm2"""
    if angle_deg <= 0 or re_area <= 0 or load_kg <= 0:
        return 0.0
    angle_rad = math.radians(angle_deg)
    sin_val = math.sin(angle_rad)
    if sin_val <= 0:
        return 0.0
    return round(load_kg / (re_area * sin_val), 2)


def valve_size_for_flow(flow_lpm):
    """Return cetop/NG valve size string for a given flow"""
    if flow_lpm <= 0:
        return "-"
    elif flow_lpm <= 20:
        return "NG4"
    elif flow_lpm <= 40:
        return "NG6"
    elif flow_lpm <= 80:
        return "NG10"
    elif flow_lpm <= 160:
        return "NG16"
    else:
        return "NG25"


def calc_motor_flow(displacement_cc_rev, speed_rpm):
    """Hydraulic motor/pump flow in lpm"""
    if displacement_cc_rev <= 0 or speed_rpm <= 0:
        return 0.0
    return round(displacement_cc_rev * speed_rpm / 1000, 2)


def calc_theoretical_power_kw(pressure_bar, flow_lpm):
    """Theoretical hydraulic power in kW"""
    return round(pressure_bar * flow_lpm / 600, 3)


def calc_installed_power_kw(theoretical_kw, efficiency):
    """Installed power in kW accounting for efficiency"""
    if efficiency <= 0:
        return 0.0
    return round(theoretical_kw / efficiency, 3)


def kw_to_hp(kw):
    return round(kw * 1.341, 3)


def bar_to_kgcm2(bar):
    return round(bar * 1.0197, 3)


def kgcm2_to_bar(kgcm2):
    return round(kgcm2 * 0.9807, 3)


def standard_motor_kw(required_kw):
    """Return next standard motor size above required_kw"""
    standard = [0.37, 0.55, 0.75, 1.1, 1.5, 2.2, 3.0, 3.7, 4.0, 5.5, 7.5,
                9.3, 11, 15, 18.5, 22, 30, 37, 45, 55, 75, 90, 110, 132, 160]
    for s in standard:
        if s >= required_kw:
            return s
    return required_kw


def calculate_cylinder(cyl):
    """Given a cylinder dict with raw inputs, return it with all derived fields filled."""
    bore = float(cyl.get("bore_dia", 0) or 0)
    rod = float(cyl.get("rod_dia", 0) or 0)
    stroke = float(cyl.get("stroke", 0) or 0)
    qty = int(cyl.get("qty", 1) or 1)
    t_fwd = float(cyl.get("time_fwd", 0) or 0)
    t_rev = float(cyl.get("time_rev", 0) or 0)
    load = float(cyl.get("load_kg", 0) or 0)
    angle = float(cyl.get("angle_deg", 90) or 90)

    qty = max(qty, 1)
    he_area = calc_he_area(bore)
    re_area = calc_re_area(bore, rod)
    vel_fwd = calc_velocity(stroke, t_fwd)
    vel_rev = calc_velocity(stroke, t_rev)
    # Qty identical cylinders on one row move together: flows and oil volumes
    # are for all of them, and the load is the TOTAL load shared between them.
    flow_he = round(calc_flow(he_area, vel_fwd) * qty, 3)
    flow_re = round(calc_flow(re_area, vel_rev) * qty, 3)
    area_ratio = calc_area_ratio(he_area, re_area)
    swept_vol = round(calc_swept_volume(he_area, stroke) * qty, 3)
    return_cap = round(calc_return_capacity(re_area, stroke) * qty, 3)
    load_each = load / qty
    p_he = calc_pressure_he(load_each, angle, he_area)
    p_re = calc_pressure_re(load_each, angle, re_area)
    max_flow = max(flow_he, flow_re)
    valve_size = valve_size_for_flow(max_flow)

    # return flow during extend: oil comes back from RE
    return_flow_re = round(calc_flow(re_area, vel_fwd) * qty, 3)
    # return flow during retract: oil comes back from HE
    return_flow_he = round(calc_flow(he_area, vel_rev) * qty, 3)

    return {
        **cyl,
        "qty": qty,
        "load_each": round(load_each, 2),
        "he_area": he_area,
        "re_area": re_area,
        "vel_fwd": vel_fwd,
        "vel_rev": vel_rev,
        "flow_he": flow_he,
        "flow_re": flow_re,
        "area_ratio": area_ratio,
        "swept_vol": swept_vol,
        "return_cap": return_cap,
        "p_he": p_he,
        "p_re": p_re,
        "valve_size": valve_size,
        "return_flow_re": return_flow_re,
        "return_flow_he": return_flow_he,
    }


def cylinder_steps(cylinders):
    """Group cylinders by their operation step. Cylinders sharing a step move
    together, so their flows add up (extend and retract totals taken
    separately; the larger one counts). Steps run one after another, so the
    pump is sized for the busiest step. A cylinder with no step saved (older
    projects) gets its own step, in row order — the old 'max of all' rule."""
    groups = {}
    order = []
    for pos, c in enumerate(cylinders):
        try:
            step = int(c.get("step") or 0)
        except (TypeError, ValueError):
            step = 0
        if step <= 0:
            step = pos + 1
        if step not in groups:
            groups[step] = {"step": step, "names": [], "flow_fwd": 0.0, "flow_rev": 0.0}
            order.append(step)
        g = groups[step]
        g["names"].append(c.get("name") or f"CYL {pos + 1}")
        g["flow_fwd"] += float(c.get("flow_he", 0) or 0)
        g["flow_rev"] += float(c.get("flow_re", 0) or 0)
    out = []
    for step in sorted(order):
        g = groups[step]
        g["flow_fwd"] = round(g["flow_fwd"], 2)
        g["flow_rev"] = round(g["flow_rev"], 2)
        g["flow"] = max(g["flow_fwd"], g["flow_rev"])
        out.append(g)
    return out


def calculate_power_summary(cylinders, motors, efficiency=0.75):
    """Derive system-level power requirements."""
    steps = cylinder_steps(cylinders)
    all_flows = [s["flow"] for s in steps]
    max_pressure_kgcm2 = 0.0
    for c in cylinders:
        max_pressure_kgcm2 = max(max_pressure_kgcm2, c.get("p_he", 0) or 0, c.get("p_re", 0) or 0)

    for m in motors:
        all_flows.append(m.get("flow_lpm", 0))

    max_flow_lpm = max(all_flows) if all_flows else 0.0
    max_pressure_bar = kgcm2_to_bar(max_pressure_kgcm2)

    theoretical_kw = calc_theoretical_power_kw(max_pressure_bar, max_flow_lpm)
    installed_kw = calc_installed_power_kw(theoretical_kw, efficiency)
    std_motor_kw = standard_motor_kw(installed_kw)
    installed_hp = kw_to_hp(installed_kw)

    return {
        "max_flow_lpm": round(max_flow_lpm, 2),
        "max_pressure_bar": round(max_pressure_bar, 2),
        "max_pressure_kgcm2": round(max_pressure_kgcm2, 2),
        "efficiency": efficiency,
        "theoretical_kw": theoretical_kw,
        "installed_kw": installed_kw,
        "installed_hp": installed_hp,
        "std_motor_kw": std_motor_kw,
        "std_motor_hp": kw_to_hp(std_motor_kw),
        "cyl_steps": steps,
    }


import re as _re

_CC_REV_PATTERN = _re.compile(r'(\d+\.?\d*)\s*cc\s*/?\s*rev', _re.IGNORECASE)


def extract_pump_cc(product_name):
    """Extract displacement (cc/rev) from a gear pump product name.
    e.g. 'Gear Pump-1.6CC/Rev-GP-F201.6' -> 1.6
    Returns float or None.
    """
    m = _CC_REV_PATTERN.search(product_name or "")
    return float(m.group(1)) if m else None


def calc_pump_flow(displacement_cc_rev, speed_rpm):
    """Actual pump output flow in lpm."""
    if displacement_cc_rev <= 0 or speed_rpm <= 0:
        return 0.0
    return round(displacement_cc_rev * speed_rpm / 1000, 3)


STANDARD_GEAR_PUMP_SIZES = [
    1.0, 1.6, 2.0, 2.5, 3.2, 4.0, 5.0, 6.3, 8.0,
    10.0, 12.5, 16.0, 20.0, 25.0, 32.0, 40.0
]
