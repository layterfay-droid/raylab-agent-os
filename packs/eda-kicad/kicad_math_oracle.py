#!/usr/bin/env python3
"""
kicad_math_oracle.py - Deterministic electronics math calculator.
Part of the RayLab EDA & KiCad Hardware Tool Suite.

Provides exact engineering calculations for:
1. SG3525 oscillator and switching frequency, deadtime, and timing components.
2. Resistor wattage, power dissipation, safety margins, and derating checks.
3. IPC-2152 / IPC-2221 PCB trace width and current carrying capacity.
"""

import sys
import math
import json
import argparse
from typing import Dict, Any, Optional, Tuple


class MathOracle:
    """Deterministic mathematical engine for power electronics and PCB design."""

    # -------------------------------------------------------------------------
    # 1. SG3525 PWM Controller Calculations
    # -------------------------------------------------------------------------
    @staticmethod
    def sg3525_frequency(
        rt_ohm: float,
        ct_farad: float,
        rd_ohm: float = 0.0
    ) -> Dict[str, Any]:
        """
        Calculates SG3525 oscillator frequency, push-pull output frequency, and deadtime.
        Formula: f_osc = 1 / (CT * (0.7 * RT + 3 * RD))
        For push-pull converters, each output stage runs at f_osc / 2.
        """
        if rt_ohm <= 0:
            raise ValueError("RT must be positive.")
        if ct_farad <= 0:
            raise ValueError("CT must be positive.")
        if rd_ohm < 0:
            raise ValueError("RD must be non-negative.")

        denom = ct_farad * (0.7 * rt_ohm + 3.0 * rd_ohm)
        if denom <= 0:
            raise ValueError("Invalid timing component values.")

        f_osc = 1.0 / denom
        f_output = f_osc / 2.0
        # Deadtime estimate based on discharge time: td approx 3 * RD * CT + intrinsic discharge (~200ns)
        # In typical SG3525 specs: td approx 0.5us to 1.5us when RD is 0 to 500 ohm.
        deadtime_sec = (3.0 * rd_ohm * ct_farad) + (ct_farad * 200.0)

        return {
            "oscillator_frequency_hz": round(f_osc, 2),
            "oscillator_frequency_khz": round(f_osc / 1000.0, 2),
            "output_frequency_hz": round(f_output, 2),
            "output_frequency_khz": round(f_output / 1000.0, 2),
            "deadtime_seconds": deadtime_sec,
            "deadtime_microseconds": round(deadtime_sec * 1e6, 3),
            "timing_components": {
                "rt_ohm": rt_ohm,
                "ct_farad": ct_farad,
                "rd_ohm": rd_ohm
            }
        }

    @staticmethod
    def sg3525_solve_rt(
        target_f_osc_hz: float,
        ct_farad: float,
        rd_ohm: float = 0.0
    ) -> Dict[str, Any]:
        """
        Solves for RT given desired oscillator frequency, CT, and RD.
        Formula: RT = (1 / (f_osc * CT) - 3 * RD) / 0.7
        """
        if target_f_osc_hz <= 0 or ct_farad <= 0:
            raise ValueError("Frequency and CT must be positive.")

        rt = ((1.0 / (target_f_osc_hz * ct_farad)) - (3.0 * rd_ohm)) / 0.7
        if rt <= 0:
            raise ValueError(f"Required RT is non-positive ({rt:.1f} Ohm). Increase CT or lower frequency.")

        return {
            "target_frequency_hz": target_f_osc_hz,
            "target_frequency_khz": target_f_osc_hz / 1000.0,
            "calculated_rt_ohm": round(rt, 1),
            "calculated_rt_kohm": round(rt / 1000.0, 2),
            "ct_farad": ct_farad,
            "rd_ohm": rd_ohm
        }

    # -------------------------------------------------------------------------
    # 2. Resistor Wattage & Safety Margin Check
    # -------------------------------------------------------------------------
    @staticmethod
    def resistor_power(
        r_ohm: float,
        v_volt: Optional[float] = None,
        i_amp: Optional[float] = None,
        p_watt: Optional[float] = None,
        rated_watt: float = 0.25
    ) -> Dict[str, Any]:
        """
        Calculates power dissipation and checks against standard ratings with 50% derating rule.
        """
        if r_ohm <= 0:
            raise ValueError("Resistance must be positive.")

        if p_watt is not None:
            power = p_watt
            voltage = math.sqrt(power * r_ohm)
            current = math.sqrt(power / r_ohm)
        elif v_volt is not None:
            voltage = abs(v_volt)
            power = (voltage ** 2) / r_ohm
            current = voltage / r_ohm
        elif i_amp is not None:
            current = abs(i_amp)
            power = (current ** 2) * r_ohm
            voltage = current * r_ohm
        else:
            raise ValueError("Must provide either voltage (v_volt), current (i_amp), or power (p_watt).")

        load_percentage = (power / rated_watt) * 100.0 if rated_watt > 0 else 0.0
        safety_margin_pct = ((rated_watt - power) / rated_watt) * 100.0 if rated_watt > 0 else 0.0

        # Determine status
        if power > rated_watt:
            status = "OVERLOAD"
            status_desc = f"Exceeds rating ({load_percentage:.1f}% of {rated_watt}W)"
        elif load_percentage > 50.0:
            status = "WARNING_HIGH_LOAD"
            status_desc = f"Exceeds 50% derating guideline ({load_percentage:.1f}% of {rated_watt}W)"
        else:
            status = "SAFE"
            status_desc = f"Safe operating condition ({load_percentage:.1f}% of {rated_watt}W)"

        # Standard power ratings: 0.125, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0
        standard_ratings = [0.125, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0, 25.0, 50.0]
        # Recommended rating has at least 2x safety margin (50% derating)
        rec_min = power * 2.0
        recommended_rating = next((r for r in standard_ratings if r >= rec_min), standard_ratings[-1])

        return {
            "status": status,
            "status_description": status_desc,
            "resistance_ohm": r_ohm,
            "voltage_volt": round(voltage, 4),
            "current_amp": round(current, 4),
            "power_dissipated_watt": round(power, 4),
            "power_dissipated_milliwatt": round(power * 1000.0, 2),
            "rated_watt": rated_watt,
            "load_percentage": round(load_percentage, 1),
            "safety_margin_percentage": round(safety_margin_pct, 1),
            "recommended_rating_watt": recommended_rating
        }

    # -------------------------------------------------------------------------
    # 3. IPC-2152 / IPC-2221 PCB Trace Width & Current Carrying Capacity
    # -------------------------------------------------------------------------
    @staticmethod
    def trace_width_from_current(
        current_amp: float,
        temp_rise_c: float = 10.0,
        copper_oz: float = 1.0,
        is_internal: bool = False,
        safety_factor: float = 1.25
    ) -> Dict[str, Any]:
        """
        Calculates required PCB trace width in mm and mils for a target current using IPC-2221/IPC-2152.
        Formula:
          I = k * (delta_T ^ b) * (A ^ c)
          where:
            external: k = 0.048, b = 0.44, c = 0.725
            internal: k = 0.024, b = 0.44, c = 0.725
            A = Area in mils^2
            Thickness = copper_oz * 1.378 mils (approx 35um per 1oz)
            Width = A / Thickness
        """
        if current_amp <= 0:
            raise ValueError("Current must be positive.")
        if temp_rise_c <= 0:
            raise ValueError("Temperature rise must be positive.")
        if copper_oz <= 0:
            raise ValueError("Copper weight must be positive.")

        effective_current = current_amp * safety_factor

        if is_internal:
            k = 0.024
        else:
            k = 0.048
        b = 0.44
        c = 0.725

        # Area in sq mils
        area_sq_mils = (effective_current / (k * (temp_rise_c ** b))) ** (1.0 / c)

        # Thickness: 1 oz copper approx 1.378 mils (0.035 mm)
        thickness_mils = copper_oz * 1.378
        thickness_mm = copper_oz * 0.035

        width_mils = area_sq_mils / thickness_mils
        width_mm = width_mils * 0.0254

        # Raw (no safety factor)
        raw_area = (current_amp / (k * (temp_rise_c ** b))) ** (1.0 / c)
        raw_width_mm = (raw_area / thickness_mils) * 0.0254

        return {
            "current_amp": current_amp,
            "safety_factor": safety_factor,
            "effective_design_current_amp": round(effective_current, 3),
            "temp_rise_c": temp_rise_c,
            "copper_weight_oz": copper_oz,
            "copper_thickness_mm": round(thickness_mm, 4),
            "layer_type": "internal" if is_internal else "external",
            "minimum_width_mm": round(raw_width_mm, 3),
            "minimum_width_mils": round(raw_width_mm / 0.0254, 1),
            "recommended_width_mm": round(width_mm, 3),
            "recommended_width_mils": round(width_mils, 1)
        }

    @staticmethod
    def current_capacity_from_trace_width(
        width_mm: float,
        temp_rise_c: float = 10.0,
        copper_oz: float = 1.0,
        is_internal: bool = False
    ) -> Dict[str, Any]:
        """
        Calculates maximum current carrying capacity of a given trace width using IPC-2221.
        """
        if width_mm <= 0:
            raise ValueError("Width must be positive.")
        if temp_rise_c <= 0:
            raise ValueError("Temperature rise must be positive.")
        if copper_oz <= 0:
            raise ValueError("Copper weight must be positive.")

        if is_internal:
            k = 0.024
        else:
            k = 0.048
        b = 0.44
        c = 0.725

        width_mils = width_mm / 0.0254
        thickness_mils = copper_oz * 1.378
        area_sq_mils = width_mils * thickness_mils

        max_current = k * (temp_rise_c ** b) * (area_sq_mils ** c)
        # Safe continuous current with standard 1.25x derating
        safe_current = max_current / 1.25

        return {
            "width_mm": width_mm,
            "width_mils": round(width_mils, 1),
            "copper_weight_oz": copper_oz,
            "temp_rise_c": temp_rise_c,
            "layer_type": "internal" if is_internal else "external",
            "max_current_capacity_amp": round(max_current, 3),
            "safe_continuous_current_amp": round(safe_current, 3)
        }


def main():
    parser = argparse.ArgumentParser(description="RayLab EDA Math Oracle - Electronics calculations")
    subparsers = parser.add_subparsers(dest="subcommand", help="Subcommand to execute")

    # SG3525
    sg_parser = subparsers.add_parser("sg3525", help="SG3525 oscillator and output frequency calculations")
    sg_parser.add_argument("--rt", type=float, required=True, help="RT resistor value in Ohms")
    sg_parser.add_argument("--ct", type=float, required=True, help="CT capacitor value in Farads (e.g. 1e-9)")
    sg_parser.add_argument("--rd", type=float, default=0.0, help="RD deadtime resistor in Ohms (default: 0)")
    sg_parser.add_argument("--json", action="store_true", help="Output JSON")

    # SG3525 RT Solver
    sg_solve_parser = subparsers.add_parser("sg3525-solve-rt", help="Solve RT for target oscillator frequency")
    sg_solve_parser.add_argument("--freq", type=float, required=True, help="Target oscillator frequency in Hz")
    sg_solve_parser.add_argument("--ct", type=float, required=True, help="CT capacitor value in Farads (e.g. 1e-9)")
    sg_solve_parser.add_argument("--rd", type=float, default=0.0, help="RD deadtime resistor in Ohms (default: 0)")
    sg_solve_parser.add_argument("--json", action="store_true", help="Output JSON")

    # Resistor
    res_parser = subparsers.add_parser("resistor", help="Resistor wattage & safety margin check")
    res_parser.add_argument("--r", type=float, required=True, help="Resistance in Ohms")
    res_parser.add_argument("--v", type=float, default=None, help="Voltage across resistor in Volts")
    res_parser.add_argument("--i", type=float, default=None, help="Current through resistor in Amps")
    res_parser.add_argument("--p", type=float, default=None, help="Power in Watts")
    res_parser.add_argument("--rating", type=float, default=0.25, help="Rated wattage (default: 0.25W)")
    res_parser.add_argument("--json", action="store_true", help="Output JSON")

    # Trace width
    trace_parser = subparsers.add_parser("trace", help="Calculate required trace width for current")
    trace_parser.add_argument("--current", type=float, required=True, help="Current in Amps")
    trace_parser.add_argument("--copper", type=float, default=1.0, help="Copper weight in oz (default: 1.0)")
    trace_parser.add_argument("--temp-rise", type=float, default=10.0, help="Temperature rise in °C (default: 10)")
    trace_parser.add_argument("--internal", action="store_true", help="Internal trace layer")
    trace_parser.add_argument("--safety-factor", type=float, default=1.25, help="Safety factor (default: 1.25)")
    trace_parser.add_argument("--json", action="store_true", help="Output JSON")

    # Trace capacity
    cap_parser = subparsers.add_parser("trace-capacity", help="Calculate current capacity for trace width")
    cap_parser.add_argument("--width", type=float, required=True, help="Trace width in mm")
    cap_parser.add_argument("--copper", type=float, default=1.0, help="Copper weight in oz (default: 1.0)")
    cap_parser.add_argument("--temp-rise", type=float, default=10.0, help="Temperature rise in °C (default: 10)")
    cap_parser.add_argument("--internal", action="store_true", help="Internal trace layer")
    cap_parser.add_argument("--json", action="store_true", help="Output JSON")

    args = parser.parse_args()
    if not args.subcommand:
        parser.print_help()
        sys.exit(1)

    oracle = MathOracle()

    if args.subcommand == "sg3525":
        res = oracle.sg3525_frequency(rt_ohm=args.rt, ct_farad=args.ct, rd_ohm=args.rd)
    elif args.subcommand == "sg3525-solve-rt":
        res = oracle.sg3525_solve_rt(target_f_osc_hz=args.freq, ct_farad=args.ct, rd_ohm=args.rd)
    elif args.subcommand == "resistor":
        res = oracle.resistor_power(r_ohm=args.r, v_volt=args.v, i_amp=args.i, p_watt=args.p, rated_watt=args.rating)
    elif args.subcommand == "trace":
        res = oracle.trace_width_from_current(
            current_amp=args.current,
            temp_rise_c=args.temp_rise,
            copper_oz=args.copper,
            is_internal=args.internal,
            safety_factor=args.safety_factor
        )
    elif args.subcommand == "trace-capacity":
        res = oracle.current_capacity_from_trace_width(
            width_mm=args.width,
            temp_rise_c=args.temp_rise,
            copper_oz=args.copper,
            is_internal=args.internal
        )
    else:
        res = {"error": f"Unknown subcommand: {args.subcommand}"}

    print(json.dumps(res, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
