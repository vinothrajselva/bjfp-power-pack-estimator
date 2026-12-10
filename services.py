"""Shared save/calculation services.

Used by BOTH the step-page POST handlers and the guided-call chat
orchestrator, so the logic for persisting cylinder / hyd-motor / power
data lives in exactly one place.
"""

from database import db
from calculations import (calculate_cylinder, calculate_power_summary,
                          calc_pump_flow, calc_theoretical_power_kw,
                          calc_installed_power_kw, kw_to_hp, standard_motor_kw)


def save_cylinder_data(project, cyls):
    """cyls: list of raw cylinder input dicts (bore_dia, rod_dia, stroke, qty,
    time_fwd, time_rev, load_kg, angle_deg). Calculates derived fields and
    stores on the project. Returns the calculated list."""
    calculated = [calculate_cylinder(c) for c in cyls]
    project.cylinder_data = calculated
    db.session.commit()
    return calculated


def save_hyd_motors(project, motors):
    """motors: list of {name, displacement, speed} (strings ok). Rows without
    a displacement are skipped. Returns the stored list."""
    motor_list = []
    for i, m in enumerate(motors):
        disp = float(m.get("displacement") or 0)
        if not disp:
            continue
        speed = float(m.get("speed") or 0)
        motor_list.append({"name": m.get("name") or f"HM-{i+1}",
                           "displacement": disp, "speed": speed,
                           "flow_lpm": calc_pump_flow(disp, speed)})
    project.motor_data = motor_list
    db.session.commit()
    return motor_list


def save_power_data(project, form):
    """form: dict-like with the same keys the Power Calculation page posts
    (pump_*, motor_*, pump_speed, manual_pressure, efficiency)."""
    pump_odoo_id = form.get("pump_odoo_id", "")
    pump_name    = form.get("pump_name", "")
    pump_code    = form.get("pump_code", "")
    pump_disp    = float(form.get("pump_displacement", 0) or 0)
    pump_price   = float(form.get("pump_price", 0) or 0)
    pump_speed   = float(form.get("pump_speed", 1440) or 1440)
    pump_flow    = calc_pump_flow(pump_disp, pump_speed)
    manual_p_bar = float(form.get("manual_pressure", 0) or 0)
    efficiency   = float(form.get("efficiency", 0.75) or 0.75)

    motor_odoo_id = form.get("motor_odoo_id", "")
    motor_name    = form.get("motor_name", "")
    motor_code    = form.get("motor_code", "")
    motor_price   = float(form.get("motor_price", 0) or 0)

    motor_list = project.motor_data or []

    # Power calc from pump (manual inputs override cylinder-derived values)
    if pump_flow > 0 and manual_p_bar > 0:
        theo_kw = calc_theoretical_power_kw(manual_p_bar, pump_flow)
        inst_kw = calc_installed_power_kw(theo_kw, efficiency)
        inst_hp = kw_to_hp(inst_kw)
        std_kw  = standard_motor_kw(inst_kw)
        std_hp  = kw_to_hp(std_kw)
    else:
        # Fallback: derive from cylinders
        cyls = [calculate_cylinder(c) for c in (project.cylinder_data or [])]
        base = calculate_power_summary(cyls, motor_list, efficiency)
        theo_kw = base["theoretical_kw"]
        inst_kw = base["installed_kw"]
        inst_hp = base["installed_hp"]
        std_kw  = base["std_motor_kw"]
        std_hp  = base["std_motor_hp"]

    # Cylinder-derived max values (for reference)
    cyls = [calculate_cylinder(c) for c in (project.cylinder_data or [])]
    cyl_summary = calculate_power_summary(cyls, motor_list, efficiency)

    # Preserve chat-sourced prefill keys (e.g. required_flow_lpm) if present
    prev = project.power_data or {}

    project.power_data = {
        # cylinder-derived (reference)
        "cyl_max_flow_lpm":     cyl_summary.get("max_flow_lpm", 0),
        "cyl_max_pressure_bar": cyl_summary.get("max_pressure_bar", 0),
        "cyl_max_pressure_kgcm2": cyl_summary.get("max_pressure_kgcm2", 0),
        # chat prefill carried through (if any)
        "required_flow_lpm": prev.get("required_flow_lpm"),
        # pump selection
        "pump_odoo_id":    pump_odoo_id,
        "pump_name":       pump_name,
        "pump_code":       pump_code,
        "pump_price":      pump_price,
        "pump_displacement": pump_disp,
        "pump_speed":      pump_speed,
        "pump_flow":       pump_flow,
        # electric motor selection
        "motor_odoo_id":   motor_odoo_id,
        "motor_name":      motor_name,
        "motor_code":      motor_code,
        "motor_price":     motor_price,
        # manual overrides
        "manual_pressure_bar": manual_p_bar,
        "efficiency":      efficiency,
        # power result
        "theoretical_kw":  theo_kw,
        "installed_kw":    inst_kw,
        "installed_hp":    inst_hp,
        "std_motor_kw":    std_kw,
        "std_motor_hp":    std_hp,
        # expose for PDF / offer (use pump flow & manual pressure if set)
        "max_flow_lpm":    pump_flow if pump_flow > 0 else cyl_summary.get("max_flow_lpm", 0),
        "max_pressure_bar": manual_p_bar if manual_p_bar > 0 else cyl_summary.get("max_pressure_bar", 0),
    }
    db.session.commit()
    return project.power_data


def merge_power_prefill(project, manual_pressure_bar=None, required_flow_lpm=None,
                        efficiency=0.75, clear_required_flow=False):
    """Merge chat-sourced values into power_data WITHOUT overwriting a full
    power calculation. Used by the guided-call finalizer to pre-fill the
    Power Calculation page."""
    power = dict(project.power_data or {})
    if manual_pressure_bar is not None:
        power["manual_pressure_bar"] = round(float(manual_pressure_bar), 1)
    if required_flow_lpm is not None:
        power["required_flow_lpm"] = round(float(required_flow_lpm), 2)
    elif clear_required_flow:
        power.pop("required_flow_lpm", None)
    power.setdefault("efficiency", efficiency)
    project.power_data = power
    db.session.commit()
    return power
