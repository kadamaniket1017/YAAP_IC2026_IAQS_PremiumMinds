"""
Retirement Together — Household Retirement Twin (Round 2 Interactive Prototype)
Team Premium Minds | Actuaries Institute Innovation Challenge 2026 (IC26)

WHAT THIS IS
------------
A working, interactive prototype of the Round 1 pitch's Year-1 innovation: the
Household Retirement Twin, interpreted for members by a governed LIFE Agent.

This build extends the original demo with the two gaps most likely to be
probed by judges:

1. INDEPENDENT RETIREMENT AGES — Partner A and Partner B can retire in
   different years. Each partner accumulates (Super Guarantee contributions
   on salary) while still working, and independently drawsdown (ATO minimum
   drawdown on their OWN balance) once retired. The household view is built
   by combining two independently-modelled individual cashflows, not by
   assuming both retire on day one.

2. INDIVIDUAL CASHFLOW MODELLING — a dedicated "Individual Cashflows" tab
   shows each partner's own balance, contributions, and withdrawals
   separately, alongside the combined household view — exactly the
   "my balance" vs "our household income" contrast the Round 1 pitch argues
   existing funds cannot show.

A judge can also trigger the two "material life events" the Round 1
submission describes — a Care Event and a Partner Death — to see the Care
Income Booster (Year 3+) and Survivor Reset (Year 2) recalculate the
household's outlook live, exactly as described in Appendix B (Member
Journey) of the submission.

This is a decision-support PROTOTYPE, not a licensed actuarial or financial
advice tool. All projections are deterministic, illustrative, and built on
simplified versions of real Australian rules so the mechanics stay
transparent to a judging panel. Every constant below is dated and sourced.

DATA SOURCES (current as at the 2026 rates period unless noted)
-----------------------------------------------------------------
- Age Pension maximum rates, effective 20 March 2026 (Services Australia)
- Age Pension assets-test lower thresholds & taper rate, effective 20 March
  2026 (Services Australia) — taper is $3/fortnight per $1,000 of assets
  above the threshold, i.e. ~7.8% p.a. on the excess
- Age Pension eligibility age: 67 (Services Australia)
- ATO minimum annual pension drawdown percentages by age, account-based
  pensions (Australian Taxation Office)
- ASFA Retirement Standard, March quarter 2026 — Modest / Comfortable annual
  budgets for singles and couples (homeowners), used as editable spending
  defaults only
- Superannuation Guarantee rate: 12% (as cited in the YAAB IC26 Information
  Pack background)

None of these figures are financial advice and should be re-verified against
the live source before any member-facing use.

KEY SIMPLIFICATION (disclosed, not hidden — flagged again in-app):
Real Age Pension means-testing for a couple where only one partner has
reached Age Pension age and retired is genuinely complex (deeming rules,
partnered-rate assessment even while one partner still works). This
prototype approximates that "mixed" state using the single means-test
settings for the eligible partner, and states this openly in the sidebar,
the LIFE Agent narrative, and the Data Sources tab.
"""

import streamlit as st
import pandas as pd
import altair as alt
import time

# NOTE: Google deprecated the old `google-generativeai` package (genai.configure /
# genai.GenerativeModel) in favour of the unified `google-genai` SDK
# (from google import genai; genai.Client(...)). requirements.txt installs
# `google-genai`.
try:
    from google import genai
    from google.genai import types as genai_types
    GEMINI_AVAILABLE = True
except ImportError:
    GEMINI_AVAILABLE = False

# ---------------------------------------------------------------------------
# 1. AUTHENTIC AUSTRALIAN MARKET CONSTANTS (cited above)
# ---------------------------------------------------------------------------

AGE_PENSION_AGE = 67

# Age Pension maximum annual rates, effective 20 March 2026 (Services Australia)
PENSION_MAX_SINGLE = 31_223
PENSION_MAX_COUPLE_COMBINED = 47_070

# Assets-test lower thresholds (homeowner), effective 20 March 2026
ASSETS_THRESHOLD_SINGLE_HOMEOWNER = 321_500
ASSETS_THRESHOLD_COUPLE_HOMEOWNER = 481_500

# Taper: pension reduces $3/fortnight per $1,000 of assets above threshold
# => 26 fortnights/yr * $3 / $1,000 = 7.8% p.a. effective taper on the excess
ASSETS_TAPER_RATE_PA = 0.078

# ATO minimum account-based pension drawdown rates by age bracket
MIN_DRAWDOWN_BRACKETS = [
    (65, 0.04),
    (75, 0.05),
    (80, 0.06),
    (85, 0.07),
    (90, 0.09),
    (95, 0.11),
    (999, 0.14),
]

def min_drawdown_rate(age: int) -> float:
    if age < 65:
        return 0.04
    for upper, rate in MIN_DRAWDOWN_BRACKETS:
        if age < upper:
            return rate
    return 0.14

# ASFA Retirement Standard, March quarter 2026 (homeowners) — editable defaults
ASFA_DEFAULTS = {
    "Modest — single": 36_434,
    "Modest — couple": 52_473,
    "Comfortable — single": 55_923,
    "Comfortable — couple": 78_566,
}

SUPER_GUARANTEE_RATE = 0.12  # current SG rate, cited in IC26 background pack

# Rough average life expectancy AT AGE 65 (i.e. age reached), ABS Life Tables
# 2020-2022, national averages. Used only to SUGGEST a sensible default
# projection horizon per person — the member can always override it with the
# horizon slider. This is a coarse, population-level simplification (no
# smoker/health/postcode adjustment) and is disclosed as such in-app.
GENDER_LIFE_EXPECTANCY_AGE = {
    "Female": 87,
    "Male": 85,
    "Non-binary / prefer not to say": 86,  # simple average of the above
}


def suggested_horizon_age(genders_and_ages):
    """Given a list of (gender, current_age) tuples for everyone in the plan,
    suggest a projection horizon = the OLDEST of their individual life
    expectancy ages, rounded up to the nearest 5 — because a household plan
    needs to last as long as the longer-lived member, not the average."""
    candidates = []
    for gender, current_age in genders_and_ages:
        if current_age is None:
            continue
        exp_age = GENDER_LIFE_EXPECTANCY_AGE.get(gender, 86)
        candidates.append(max(exp_age, current_age + 1))
    if not candidates:
        return 90
    horizon = max(candidates)
    return int(min(100, max(80, -(-horizon // 5) * 5)))  # round up to nearest 5, clamp 80-100


def age_pension_income(assets, is_couple, homeowner=True):
    """Simplified assets-test estimate of annual Age Pension income for an
    already-eligible (age-qualified, retired) person/couple."""
    threshold = ASSETS_THRESHOLD_COUPLE_HOMEOWNER if is_couple else ASSETS_THRESHOLD_SINGLE_HOMEOWNER
    max_rate = PENSION_MAX_COUPLE_COMBINED if is_couple else PENSION_MAX_SINGLE
    if not homeowner:
        threshold += 200_000  # higher asset-free area for non-homeowners (simplified)
    excess = max(0.0, assets - threshold)
    reduction = excess * ASSETS_TAPER_RATE_PA
    return max(0.0, max_rate - reduction)


# ---------------------------------------------------------------------------
# 2. THE HOUSEHOLD RETIREMENT TWIN — projection engine
# ---------------------------------------------------------------------------
# Mirrors the "transparent actuarial projection engine" in the Round 1 pitch.
# It does not decide anything for the member — it deterministically projects
# one scenario at a time so the LIFE Agent has something concrete to explain.
#
# Each partner is modelled independently through two life phases:
#   ACCUMULATION (age < that partner's retirement age): balance grows with
#     investment return plus Super Guarantee contributions on salary. No
#     drawdown, no Age Pension.
#   DECUMULATION (age >= that partner's retirement age): balance draws down
#     at (at least) the ATO minimum rate on THEIR OWN balance. Any household
#     spending gap beyond the two minimum drawdowns plus Age Pension plus
#     Care Booster income is drawn pro-rata from whichever partner(s) are
#     retired, in proportion to their remaining balance.
#
# Age Pension eligibility requires BOTH age >= 67 AND retired. If a couple
# has only one partner eligible ("mixed" household), this prototype applies
# the single means-test settings to that partner's own assets share — a
# disclosed simplification (see module docstring and the Data Sources tab).

def project_twin(
    age_a0, retire_a, balance_a0, salary_a,
    is_couple, age_b0=None, retire_b=None, balance_b0=None, salary_b=None,
    other_assets=0, annual_spend=60_000, homeowner=True, return_rate=0.06,
    horizon_age_a=90,
    care_partner=None, care_event_age=None, care_booster_annual=0,
    death_partner=None, death_age=None, survivor_spend=None,
    display_horizon_a=None, display_horizon_b=None,
):
    rows = []
    bal_a, bal_b = balance_a0, (balance_b0 or 0.0)
    couple_now = is_couple
    spend = annual_spend
    alive_a, alive_b = True, is_couple  # persists across years once a death event fires

    years = horizon_age_a - age_a0 + 1
    for t in range(years):
        age_a = age_a0 + t
        age_b = (age_b0 + t) if is_couple else None

        # Household maths always has to keep running for BOTH partners'
        # balances as long as either one's own selected horizon needs it
        # (see years_needed_a/years_needed_b in the sidebar) — that's what
        # lets the longer-lived partner's own horizon be fully covered.
        # These two flags are display-only: they mark a partner as having
        # passed the age THEY (or their own gender-default) were projected
        # to, even though they're still alive in the simulation and still
        # contributing to the household totals. The UI uses these to stop
        # showing that partner's own age/rows once their own horizon is
        # behind them, without truncating the household figures themselves.
        beyond_horizon_a = (display_horizon_a is not None) and (age_a > display_horizon_a)
        beyond_horizon_b = (
            is_couple and display_horizon_b is not None
            and age_b is not None and age_b > display_horizon_b
        )

        opening_a, opening_b = bal_a, bal_b
        event_note = ""

        # --- Retirement transition events (informational, no calc change) --
        if age_a == retire_a:
            event_note = (event_note + " Partner A retires").strip()
        if is_couple and age_b == retire_b:
            event_note = (event_note + " · Partner B retires").strip(" ·")

        # --- Survivor Reset trigger -----------------------------------------
        if (
            couple_now and death_partner is not None and death_age is not None
            and ((death_partner == "A" and age_a == death_age)
                 or (death_partner == "B" and age_b == death_age))
        ):
            # Simplified death-benefit assumption: the deceased partner's
            # remaining balance is paid to the survivor (reversionary /
            # death-benefit rollover), consistent with "existing death-benefit
            # process completes as normal" in the Round 1 script.
            if death_partner == "A":
                opening_b = opening_b + opening_a
                opening_a = 0.0
                alive_a = False
            else:
                opening_a = opening_a + opening_b
                opening_b = 0.0
                alive_b = False
            couple_now = False
            if survivor_spend is not None:
                spend = survivor_spend
            event_note = (event_note + " · Survivor Reset triggered").strip(" ·")

        # --- Retirement status this year (deceased partner is permanently
        # excluded from contributions, drawdowns, and balance growth) --------
        a_retired = alive_a and age_a >= retire_a
        b_retired = is_couple and alive_b and age_b is not None and age_b >= retire_b
        a_working = alive_a and not a_retired
        b_working = is_couple and alive_b and not b_retired

        # --- Contributions (accumulation phase) ------------------------------
        contrib_a = (salary_a or 0.0) * SUPER_GUARANTEE_RATE if a_working else 0.0
        contrib_b = (salary_b or 0.0) * SUPER_GUARANTEE_RATE if b_working else 0.0

        # --- Care Income Booster trigger -------------------------------------
        care_income = 0.0
        if care_partner is not None and care_event_age is not None:
            trigger_age = age_a if care_partner == "A" else (age_b if is_couple else None)
            if trigger_age is not None and trigger_age >= care_event_age:
                care_income = care_booster_annual
                if trigger_age == care_event_age:
                    event_note = (event_note + " · Care Booster triggered").strip(" ·")

        # --- Age Pension (household or single, eligibility-gated) -----------
        eligible_a = a_retired and age_a >= AGE_PENSION_AGE
        eligible_b = b_retired and age_b is not None and age_b >= AGE_PENSION_AGE
        household_assets = opening_a + opening_b + other_assets

        if couple_now and eligible_a and eligible_b:
            pension = age_pension_income(household_assets, is_couple=True, homeowner=homeowner)
            pension_basis = "Couple rate (both eligible)"
        elif couple_now and (eligible_a or eligible_b):
            # Mixed household — disclosed simplification: single means-test
            # settings applied to the eligible partner's share of assets.
            pension = age_pension_income(household_assets, is_couple=False, homeowner=homeowner)
            pension_basis = "Single-rate approximation (only one partner eligible)"
        elif (not couple_now) and (eligible_a or eligible_b):
            pension = age_pension_income(household_assets, is_couple=False, homeowner=homeowner)
            pension_basis = "Single rate"
        else:
            pension = 0.0
            pension_basis = "Not yet eligible"

        # --- Drawdown: minimums first, then pro-rata top-up for any gap -----
        min_draw_a = opening_a * min_drawdown_rate(age_a) if a_retired else 0.0
        min_draw_b = opening_b * min_drawdown_rate(age_b) if b_retired and age_b is not None else 0.0

        income_before_topup = pension + care_income + min_draw_a + min_draw_b
        gap = max(0.0, spend - income_before_topup)

        avail_a = max(0.0, opening_a - min_draw_a) if a_retired else 0.0
        avail_b = max(0.0, opening_b - min_draw_b) if b_retired else 0.0
        total_avail = avail_a + avail_b
        if total_avail > 0 and gap > 0:
            extra_a = gap * (avail_a / total_avail)
            extra_b = gap * (avail_b / total_avail)
        else:
            extra_a = extra_b = 0.0

        withdrawal_a = min(opening_a, min_draw_a + extra_a) if a_retired else 0.0
        withdrawal_b = min(opening_b, min_draw_b + extra_b) if b_retired else 0.0

        closing_a = max(0.0, opening_a - withdrawal_a + contrib_a)
        closing_a = closing_a * (1 + return_rate) if closing_a > 0 else 0.0
        closing_b = max(0.0, opening_b - withdrawal_b + contrib_b)
        closing_b = closing_b * (1 + return_rate) if closing_b > 0 else 0.0

        total_income = pension + care_income + withdrawal_a + withdrawal_b
        shortfall = max(0.0, spend - total_income)

        # Household-level reference age: normally Partner A's age (matches
        # every prior behaviour when both partners are alive, or for an
        # individual plan). If Partner A has passed away, the household's
        # ongoing timeline is really about the SURVIVING partner from that
        # point on, so the reference switches to Partner B's actual age
        # rather than continuing to count Partner A's hypothetical age as
        # if he were still aging.
        if alive_a:
            household_age = age_a
        elif is_couple and alive_b:
            household_age = age_b
        else:
            household_age = age_a

        rows.append({
            "Household age": household_age,
            "Age (Partner A)": age_a if alive_a else None,
            "Age (Partner B)": (age_b if alive_b else None) if is_couple else None,
            "Partner A balance": opening_a,
            "Partner A contribution": contrib_a,
            "Partner A withdrawal": withdrawal_a,
            "Partner A closing balance": closing_a,
            "Partner A status": "Deceased" if not alive_a else ("Retired" if a_retired else "Working"),
            "Partner B balance": opening_b if is_couple else None,
            "Partner B contribution": contrib_b if is_couple else None,
            "Partner B withdrawal": withdrawal_b if is_couple else None,
            "Partner B closing balance": closing_b if is_couple else None,
            "Partner B status": (("Deceased" if not alive_b else ("Retired" if b_retired else "Working")) if is_couple else None),
            "Household balance": opening_a + opening_b,
            "Household balance (end of year)": closing_a + closing_b,
            "Age Pension": pension,
            "Age Pension basis": pension_basis,
            "Care Booster income": care_income,
            "Total income": total_income,
            "Target spend": spend,
            "Shortfall": shortfall,
            "Household status": "Couple" if couple_now else "Single",
            "Event": event_note,
            "Partner A beyond own horizon": beyond_horizon_a,
            "Partner B beyond own horizon": beyond_horizon_b if is_couple else False,
        })

        bal_a, bal_b = closing_a, closing_b

    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 3. THE LIFE AGENT — governed, rule-based narrative interpreter
# ---------------------------------------------------------------------------
# "LIFE interprets the context, calls only approved actuarial scenarios, and
# explains the quantified effect in plain language. It cannot perform
# unrestricted financial advice." This function is that governed interface:
# it only ever describes the Twin's own output, in plain language, and
# explicitly flags when a case should route to authorised advice.

def life_agent_narrative(df: pd.DataFrame, is_couple: bool, retire_a: int, retire_b) -> str:
    depletion = df[df["Household balance (end of year)"] <= 0]
    first_shortfall = df[df["Shortfall"] > 0]
    lines = []
    household_word = "household" if is_couple else "retirement"

    lines.append(f"Partner A is projected to retire at age {retire_a}.")
    if is_couple and retire_b:
        gap_years = abs(retire_b - retire_a)
        if gap_years > 0:
            lines.append(
                f"Partner B is projected to retire at age {retire_b} — "
                f"{gap_years} year(s) {'after' if retire_b > retire_a else 'before'} Partner A. "
                f"Until both have retired, the Twin keeps contributing (not drawing down) "
                f"whichever partner is still working, and the Age Pension is not assessed "
                f"until both partners are retired and age-eligible."
            )
        else:
            lines.append("Partner B is projected to retire in the same year as Partner A.")

    age_label = "household age" if is_couple else "your age"

    if depletion.empty:
        last_age = int(df["Household age"].max())
        lines.append(
            f"Your {household_word} balance is projected to remain positive through "
            f"to {age_label} {last_age} under these assumptions."
        )
    else:
        depletion_age = int(depletion["Household age"].iloc[0])
        lines.append(
            f"⚠️ Under these assumptions, your {household_word} balance is projected to "
            f"be exhausted at around {age_label} {depletion_age}. From that point, "
            f"income would rely on the Age Pension alone unless spending, retirement "
            f"age, or contributions change."
        )

    if not first_shortfall.empty:
        gap_age = int(first_shortfall["Household age"].iloc[0])
        avg_gap = first_shortfall["Shortfall"].mean()
        lines.append(
            f"From around age {gap_age}, projected income falls short of your target "
            f"spending by an average of ~${avg_gap:,.0f}/year in years where a gap occurs."
        )

    events = df[df["Event"] != ""]
    for _, row in events.iterrows():
        lines.append(f"At {age_label} {int(row['Household age'])}: {row['Event']}.")

    if not depletion.empty or not first_shortfall.empty:
        lines.append(
            "This looks like a material change to your retirement outlook. "
            "I've quantified the effect above — for a decision on contributions, "
            "drawdown strategy, or insurance, this should be routed to authorised "
            "financial advice or a licensed adviser."
        )
    return "\n\n".join(lines)


def _life_governed_context(df: pd.DataFrame, is_couple: bool, retire_a: int, retire_b,
                            annual_spend: float, return_rate: float, horizon_age_a: int) -> str:
    """The baseline facts LIFE / Gemini can see up front — everything here is
    already computed by the deterministic Twin above. LIFE may ALSO call the
    run_scenario tool (see build_scenario_tool) to compute NEW facts for a
    what-if question, but it can never invent a number outside of what the
    Twin itself calculated, now or via a fresh tool call."""
    base_facts = life_agent_narrative(df, is_couple, retire_a, retire_b)
    final_bal = df["Household balance (end of year)"].iloc[-1]
    horizon = int(df["Household age"].max())
    last_row = df.iloc[-1]
    return f"""Household type: {"couple" if is_couple else "single"}
Partner A current planned retirement age: {retire_a}
Partner B current planned retirement age: {retire_b if is_couple else "N/A"}
Current target annual spend once retired: ${annual_spend:,.0f}
Current assumed investment return: {return_rate * 100:.1f}% p.a.
Current projection horizon (Partner A's age scale): {horizon_age_a}
Projected household balance at household age {horizon}: ${final_bal:,.0f}
Latest year Age Pension basis used: {last_row['Age Pension basis']}
Computed facts for the CURRENT settings above (ground truth — do not contradict
or add numbers beyond these unless you call run_scenario to compute a new set):
{base_facts}"""


def _mechanics_reference_text(df: pd.DataFrame, is_couple: bool) -> str:
    """A concrete, numbers-first description of exactly how the Twin computes
    each year — the real constants used in this app, plus a worked example
    from the member's own first projected year. This exists so LIFE has
    grounded arithmetic to cite when a member asks "how"/"explain the
    calculation" questions, instead of vague filler like "our engine
    automatically calculates this for you"."""
    # Pick the first year with something actually happening (a withdrawal or
    # Age Pension payment) so the worked example isn't just all zeros from
    # the pre-retirement accumulation years — falls back to row 0 if the
    # whole projection is still accumulation-phase.
    active_rows = df[(df["Partner A withdrawal"] > 0) | (df.get("Partner B withdrawal", 0) > 0) | (df["Age Pension"] > 0)]
    example_row = active_rows.iloc[0] if not active_rows.empty else df.iloc[0]
    drawdown_schedule = ", ".join(
        f"{age}+: {rate * 100:.0f}%" for age, rate in
        [(65, 0.04), (75, 0.05), (80, 0.06), (85, 0.07), (90, 0.09), (95, 0.11), (100, 0.14)]
    )
    lines = [
        "MECHANICS REFERENCE — the ACTUAL constants and formulas this projection "
        "uses. When a member asks how a number was calculated, or how ANY feature "
        "of this tool works (including the Survivor Reset / death event or the "
        "Care Booster), cite these real figures/mechanics — this is describing "
        "deterministic tool behaviour, not giving financial advice, so answer it "
        "directly and completely rather than deflecting to a human adviser:",
        f"- Super Guarantee contribution while working: {SUPER_GUARANTEE_RATE * 100:.0f}% of salary, added only in years that partner hasn't yet retired.",
        f"- ATO minimum pension drawdown, applied to that partner's OWN opening balance once retired, by age: {drawdown_schedule}.",
        f"- Age Pension maximum: ${PENSION_MAX_SINGLE:,.0f}/yr (single) or ${PENSION_MAX_COUPLE_COMBINED:,.0f}/yr (couple, combined), "
        f"reduced by ~{ASSETS_TAPER_RATE_PA * 100:.1f}% p.a. for every dollar of assessable assets above "
        f"${ASSETS_THRESHOLD_SINGLE_HOMEOWNER:,.0f} (single) / ${ASSETS_THRESHOLD_COUPLE_HOMEOWNER:,.0f} (couple), homeowner rates. "
        "Only paid once a partner is BOTH retired AND age 67+; a mixed household (one eligible, one not) uses a disclosed single-rate approximation.",
        "- If target spend exceeds (minimum drawdown(s) + Age Pension + Care Booster income), the remaining gap is drawn "
        "pro-rata from whichever retired partner(s) have the larger remaining balance, on top of their own minimum.",
        "- Survivor Reset (what happens if a partner passes away): in the year of death, that partner's ENTIRE remaining "
        "balance is added directly to the surviving partner's balance in the same year (a simplified death-benefit "
        "rollover/reversionary-pension assumption — no tax or delay modelled). The household then switches from "
        "'Couple' to 'Single' status, the Age Pension is reassessed under single (not couple) rates/thresholds from "
        "that point, and the target spend can optionally be lowered to a new single-person figure the member sets. "
        "The deceased partner's own age/balance/withdrawal figures stop being shown from that point on (their tab "
        "reports the exact balance transferred), while the household timeline continues, tracking the survivor.",
        "- Care Booster (if simulated): from the chosen year onward, an extra fixed annual income amount is added "
        "on top of the Age Pension and withdrawals, reducing (but not eliminating) any shortfall against target spend.",
        f"- Worked example at household age {int(example_row['Household age'])}"
        + (f" (Partner A age {int(example_row['Age (Partner A)'])})" if is_couple and pd.notna(example_row.get('Age (Partner A)')) else "")
        + (f", Partner B age {int(example_row['Age (Partner B)'])}" if is_couple and pd.notna(example_row.get('Age (Partner B)')) else "")
        + f" in the member's own projection: Age Pension ${example_row['Age Pension']:,.0f} ({example_row['Age Pension basis']}), "
        + f"Partner A withdrawal ${example_row['Partner A withdrawal']:,.0f}"
        + (f", Partner B withdrawal ${example_row['Partner B withdrawal']:,.0f}" if is_couple else "")
        + f", total income ${example_row['Total income']:,.0f} against a target spend of ${example_row['Target spend']:,.0f}.",
    ]

    # If this specific household's projection actually includes a Survivor
    # Reset event, add a grounded worked example of it using the member's OWN
    # real numbers rather than only describing the mechanic abstractly.
    reset_rows = df[df["Event"].str.contains("Survivor Reset", na=False)]
    if is_couple and not reset_rows.empty:
        reset_row = reset_rows.iloc[0]
        idx = df.index.get_loc(reset_row.name)
        prior_row = df.iloc[idx - 1] if idx > 0 else None
        if prior_row is not None:
            a_bal_before = prior_row["Partner A closing balance"]
            b_bal_before = prior_row["Partner B closing balance"]
            deceased, survivor = ("A", "B") if pd.isna(reset_row.get("Age (Partner A)")) else ("B", "A")
            transferred = a_bal_before if deceased == "A" else b_bal_before
            survivor_bal_before = b_bal_before if deceased == "A" else a_bal_before
            lines.append(
                f"- Worked example of THIS household's own Survivor Reset, at household age "
                f"{int(reset_row['Household age'])}: Partner {deceased} passes away with a balance of "
                f"${transferred:,.0f}, which is added to Partner {survivor}'s balance of ${survivor_bal_before:,.0f} "
                f"— giving Partner {survivor} an opening balance of ${transferred + survivor_bal_before:,.0f} that "
                f"same year, and the household moves to 'Single' status from then on."
            )
    return "\n".join(lines)


def build_scenario_tool(base_kwargs: dict, is_couple: bool):
    """
    Builds a sandboxed function that LIFE (via Gemini automatic function
    calling) can call to re-run the Twin with different inputs. This is what
    makes "what if Partner A retires 10 years later?" actually work, instead
    of telling the member to go change the sidebar themselves.

    It is deliberately narrow: it can only re-run the SAME deterministic
    project_twin() engine used everywhere else in this app, with a small,
    fixed set of levers (retirement ages, target spend, investment return,
    horizon). It cannot change Age Pension rules, add new kinds of life
    events, or do anything the member couldn't also do with the sidebar
    controls — it has no other tool access and cannot touch real account data.
    """

    def run_scenario(
        partner_a_retirement_age: int = None,
        partner_b_retirement_age: int = None,
        annual_household_spend: float = None,
        annual_investment_return_percent: float = None,
        projection_horizon_partner_a_age: int = None,
    ) -> str:
        """Re-runs the Household Retirement Twin projection engine with one or
        more inputs changed from their current values, and returns a
        plain-language summary of the NEW projection — the same kind of
        summary already shown on screen, just recalculated for the new
        inputs. Call this whenever the member's question implies changing a
        retirement age, target spending, investment return, or projection
        horizon versus what is currently set (including relative phrasing
        like "5 years later" — work out the resulting absolute age yourself
        from the current settings you were given, then pass that absolute
        age here). Leave any parameter you don't want to change as None so it
        keeps the member's current value.

        Args:
            partner_a_retirement_age: New absolute retirement age for Partner A, or None to keep it unchanged.
            partner_b_retirement_age: New absolute retirement age for Partner B (ignored for single/individual plans), or None to keep it unchanged.
            annual_household_spend: New target annual spend in dollars once retired, or None to keep it unchanged.
            annual_investment_return_percent: New assumed net investment return, as a percentage (e.g. 5.0 for 5%), or None to keep it unchanged.
            projection_horizon_partner_a_age: New age (Partner A's age) to project the plan out to, or None to keep it unchanged.
        """
        kwargs = dict(base_kwargs)
        new_retire_a = int(partner_a_retirement_age) if partner_a_retirement_age is not None else kwargs["retire_a"]
        new_retire_b = kwargs.get("retire_b")
        kwargs["retire_a"] = new_retire_a
        if is_couple and partner_b_retirement_age is not None:
            new_retire_b = int(partner_b_retirement_age)
            kwargs["retire_b"] = new_retire_b
        if annual_household_spend is not None:
            kwargs["annual_spend"] = float(annual_household_spend)
        if annual_investment_return_percent is not None:
            kwargs["return_rate"] = float(annual_investment_return_percent) / 100.0
        if projection_horizon_partner_a_age is not None:
            kwargs["horizon_age_a"] = int(projection_horizon_partner_a_age)

        scenario_df = project_twin(**kwargs)
        narrative = life_agent_narrative(scenario_df, is_couple, new_retire_a, new_retire_b if is_couple else None)
        return (
            f"NEWLY COMPUTED scenario (Partner A retiring at {new_retire_a}"
            + (f", Partner B at {new_retire_b}" if is_couple else "")
            + f", spend ${kwargs['annual_spend']:,.0f}/yr, return {kwargs['return_rate']*100:.1f}%, "
            + f"horizon age {kwargs['horizon_age_a']}):\n{narrative}"
        )

    return run_scenario


def life_agent_answer_gemini(question: str, df: pd.DataFrame, is_couple: bool,
                              retire_a: int, retire_b, api_key: str,
                              base_kwargs: dict, annual_spend: float,
                              return_rate: float, horizon_age_a: int,
                              chat_history: list = None) -> str:
    """
    LIFE Agent free-form Q&A via Gemini — SEMI-AGENTIC, not autonomous.
    Gemini is given the already-computed baseline facts, a concrete mechanics
    reference (real constants + a worked example), recent conversation
    history for continuity, AND a single narrow, sandboxed tool (run_scenario)
    that lets it re-run the SAME deterministic Twin engine for a what-if
    question. It is never asked to invent a number itself — every figure it
    states either comes from the baseline facts/mechanics below or from a
    fresh, real call to project_twin() via the tool. Mirrors "LIFE interprets
    the context, calls only approved actuarial scenarios, and explains the
    quantified effect in plain language. It cannot perform unrestricted
    financial advice or approve high-impact transactions."
    """
    if not GEMINI_AVAILABLE:
        return "`google-genai` is not installed — see requirements.txt."
    if not api_key or not api_key.strip():
        return "Enter a Gemini API key in the sidebar to activate the AI Assistant."

    context = _life_governed_context(df, is_couple, retire_a, retire_b, annual_spend, return_rate, horizon_age_a)
    mechanics = _mechanics_reference_text(df, is_couple)
    run_scenario = build_scenario_tool(base_kwargs, is_couple)

    history_text = ""
    if chat_history:
        recent = chat_history[-6:]  # last few turns only, to keep the prompt lean
        history_text = "\n\nRecent conversation so far (for continuity — don't repeat it back verbatim):\n" + "\n".join(
            f"{'Member' if m['role'] == 'user' else 'LIFE'}: {m['content']}" for m in recent
        )

    prompt = f"""You are LIFE, a governed interpreter agent for a superannuation fund's
Household Retirement Twin. You NEVER invent numbers and you NEVER give personal
financial advice or product recommendations.

You have one tool available, run_scenario, which re-runs the fund's real
projection engine with different retirement ages, target spend, investment
return, and/or projection horizon. Whenever the member's question implies a
change to any of those (including relative phrasing like "retires 5 years
later" or "spent $10,000 more" — compute the resulting absolute value
yourself from the current settings below, then pass that absolute value to
the tool), CALL THE TOOL rather than telling the member to go change the
sidebar themselves — that instruction is only for changes the tool cannot
make (e.g. a new life event, a different lifestyle preset, or a change to
Age Pension rules).

If the member asks HOW a figure was calculated, how the projection works, or
how ANY feature/event of this tool works (including a partner's death /
Survivor Reset, the Care Booster, or Age Pension eligibility) — this is a
factual question about deterministic tool mechanics, NOT a request for
financial advice. Answer it fully and directly using the concrete constants
and worked examples in the MECHANICS REFERENCE below (cite the actual rates,
thresholds, and this household's own numbers). Do NOT deflect a "how"
question to a financial adviser, and never respond with vague, generic
language like "these are complex aspects of the underlying mechanics — you
should speak with an adviser" — that is not an acceptable answer to a "how"
question; the mechanics are fully known and disclosed below, so explain them.

Only recommend authorised financial advice / a licensed adviser when the
member is asking you to DECIDE or RECOMMEND a personal course of action for
them (e.g. "should I retire earlier", "what should I do about this gap",
"is this enough life insurance") — in that case, use the facts (running the
tool first if useful) to explain the relevant trade-off, then say the
decision itself should go to authorised advice. A "how does X work" or "what
happens if Y" question is never this case, even if X or Y involves death,
money, or a big life event.

Answer in clear, plain language, max ~180 words, and lead with the direct
answer before any framing.

Current baseline (what the member sees on screen right now):
{context}

{mechanics}
{history_text}

Member's question: {question}

Write LIFE's answer now."""

    def _try_with_tool():
        client = genai.Client(api_key=api_key.strip())
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=genai_types.GenerateContentConfig(tools=[run_scenario]),
        )
        return getattr(response, "text", None)

    def _try_without_tool():
        client = genai.Client(api_key=api_key.strip())
        fallback_prompt = prompt.replace(
            "CALL THE TOOL rather than telling the member to go change the\n"
            "sidebar themselves",
            "explain what would need to change, and suggest the member adjust "
            "the sidebar inputs and re-ask, rather than guessing",
        )
        response = client.models.generate_content(model="gemini-2.5-flash", contents=fallback_prompt)
        return getattr(response, "text", None)

    # Retry the primary (tool-enabled) call a couple of times — Gemini's
    # automatic-function-calling path occasionally hits a transient
    # 503/overload error that a short retry resolves.
    last_err = None
    for attempt in range(2):
        try:
            text = _try_with_tool()
            return text or "(Gemini returned an empty response.)"
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(1.5)

    # Fall back to a no-tool call so the member still gets a grounded answer
    # (with the same baseline facts + mechanics reference) rather than a hard
    # failure — retry once here too before giving up.
    for attempt in range(2):
        try:
            text = _try_without_tool()
            note = (
                "\n\n_(Note: couldn't run a live what-if recalculation this time — "
                f"showing the baseline explanation instead. Error: {last_err})_"
            )
            return (text or "(Gemini returned an empty response.)") + note
        except Exception as e2:
            last_err = e2
            if attempt == 0:
                time.sleep(1.5)

    return f"⚠️ LIFE couldn't reach Gemini after retrying — please try again shortly. Error: {last_err}"



# ---------------------------------------------------------------------------
# 4. STREAMLIT APP
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Retirement Together — Retirement Twin", layout="wide")

title_placeholder = st.empty()
st.caption(
    "Team Premium Minds · IC26 Round 2 interactive prototype · illustrative only, not financial advice"
)

with st.sidebar:
    # --- Household composition, FIRST thing in the left panel. Every other
    # control — including the spending preset below — depends on this choice,
    # so it has to be decided before anything else, not buried under "setup". ---
    st.header("1. Who are you planning for?")
    plan_mode = st.radio(
        "Planning scope",
        ["Just me (Individual)", "Me and my partner (Couple / Household)"],
        index=1,
        help="An Individual plan only ever asks for your own numbers — "
             "Partner B's fields won't appear, and Partner B never enters "
             "the calculation.",
    )
    is_couple = plan_mode.startswith("Me and my partner")
    scope_word = "Household" if is_couple else "Individual"
    partner_a_label = "Partner A" if is_couple else "You"
    genders = list(GENDER_LIFE_EXPECTANCY_AGE.keys())
    title_placeholder.title(f"🏠 Retirement Together — {scope_word} Retirement Twin")

    st.divider()

    # --- AI Assistant gate ---------------------------------------------------
    st.header("🤖 AI Assistant (LIFE Agent)")
    st.caption(
        "LIFE only narrates figures the Twin has already computed below — it "
        "never calculates or decides anything itself (governed, semi-agentic "
        "pattern, Round 1 Section 5)."
    )
    gemini_api_key = st.text_input(
        "Gemini API key", type="password",
        help="Get a free key at aistudio.google.com/apikey. Nothing is sent until you enter a key.",
        disabled=not GEMINI_AVAILABLE,
    )
    ai_enabled = GEMINI_AVAILABLE and bool(gemini_api_key.strip())
    if not GEMINI_AVAILABLE:
        st.warning("Install `google-genai` (see requirements.txt) to enable this.")
    elif ai_enabled:
        st.success("AI Assistant activated.")
    else:
        st.info("Enter an API key to activate free-form questions to LIFE. A rule-based explanation works without a key.")

    st.divider()
    st.header("2. Your details")
    st.subheader(partner_a_label)
    age_a = st.number_input("Current age", 40, 80, 58, key="age_a")
    gender_a = st.selectbox("Gender", genders, key="gender_a",
                             help="Used only to suggest a sensible default planning horizon below "
                                  "(rough population life expectancy) — you can always override the "
                                  "horizon slider yourself.")
    retire_a = st.number_input("Planned retirement age", 50, 75, 65, key="retire_a")
    bal_a = st.number_input("Current super balance ($)", 0, 5_000_000, 340_000, step=10_000, key="bal_a")
    salary_a = st.number_input("Current salary, if still working ($/yr)", 0, 500_000, 95_000, step=5_000, key="salary_a")

    age_b, retire_b, bal_b, salary_b, gender_b = None, None, 0.0, 0.0, None
    if is_couple:
        st.subheader("Partner B")
        age_b = st.number_input("Current age", 40, 80, 55, key="age_b")
        gender_b = st.selectbox("Gender", genders, key="gender_b")
        retire_b = st.number_input("Planned retirement age", 50, 75, 60, key="retire_b")
        bal_b = st.number_input("Current super balance ($)", 0, 5_000_000, 220_000, step=10_000, key="bal_b")
        salary_b = st.number_input("Current salary, if still working ($/yr)", 0, 500_000, 78_000, step=5_000, key="salary_b")
        if retire_b != retire_a:
            st.caption(f"↳ Partners retire {abs(retire_b - retire_a)} year(s) apart — the Twin models this explicitly.")

    st.subheader(scope_word)
    other_assets = st.number_input("Other assessable assets ($, excl. home)", 0, 2_000_000, 40_000, step=5_000)
    homeowner = st.checkbox("Own home outright", value=True)
    return_rate = st.slider("Assumed net investment return (p.a.)", 0.02, 0.09, 0.06, 0.005)

    default_horizon_a = suggested_horizon_age([(gender_a, age_a)])
    horizon_age_a_selected = st.slider(
        f"Project until {'Partner A' if is_couple else 'you'} reach{'es' if not is_couple else ''} age",
        80, 100, default_horizon_a,
    )
    st.caption(
        f"↳ Suggested default ({default_horizon_a}) is based on "
        f"{'Partner A' if is_couple else 'your'} own gender-average life expectancy "
        "(ABS Life Tables, illustrative only) — move the slider to test a longer or shorter life."
    )

    horizon_age_b_selected = None
    if is_couple:
        default_horizon_b = suggested_horizon_age([(gender_b, age_b)])
        horizon_age_b_selected = st.slider(
            "Project until Partner B reaches age",
            80, 100, default_horizon_b,
        )
        st.caption(
            f"↳ Suggested default ({default_horizon_b}) is based on Partner B's own gender-"
            "average life expectancy — set independently, so Partner B's own horizon isn't "
            "silently cut short just because Partner A's slider is set to something shorter."
        )

    # The household simulation has to run long enough to cover WHICHEVER
    # partner's own chosen horizon needs more years — otherwise the younger/
    # longer-lived partner's tail would get truncated to match the other
    # partner's age scale. Everything downstream still indexes by "Partner
    # A's age" (that's the household loop's x-axis), so we translate Partner
    # B's target age into the equivalent number of years and extend if needed.
    years_needed_a = horizon_age_a_selected - age_a + 1
    years_needed_b = (horizon_age_b_selected - age_b + 1) if (is_couple and horizon_age_b_selected is not None) else 0
    total_years = max(years_needed_a, years_needed_b)
    horizon_age_a = age_a + total_years - 1
    if is_couple and years_needed_b > years_needed_a:
        st.caption(
            f"↳ Extended to Partner A's age {horizon_age_a} (Partner B age "
            f"{horizon_age_b_selected}) so Partner B's own horizon is fully covered."
        )

    st.subheader(f"Target lifestyle (ASFA Retirement Standard, Mar-Q 2026)")
    # Only offer presets that match the scope chosen at the top of the sidebar
    # — an Individual plan can only ever see/pick a "single" preset, a Couple
    # plan can only ever see/pick a "couple" preset. This is what actually
    # prevents the mismatch (picking "single" while Partner B is still live).
    scope_suffix = "couple" if is_couple else "single"
    lifestyle_options = [k for k in ASFA_DEFAULTS if k.endswith(scope_suffix)]
    default_key = f"Comfortable — {scope_suffix}"
    lifestyle = st.selectbox("Default spending preset", lifestyle_options,
                              index=lifestyle_options.index(default_key))
    annual_spend = st.number_input(
        f"Target annual {'household ' if is_couple else ''}spend ($, once retired)",
        20_000, 200_000, ASFA_DEFAULTS[lifestyle], step=1_000,
    )

    st.divider()
    st.header("3. Simulate a life event")
    st.caption("Mirrors the Member Journey in the Round 1 Appendix B")

    sim_care = st.checkbox("Simulate a Care Event (Year 3+ Care Income Booster)")
    care_partner, care_age, care_amt = None, None, 0
    if sim_care:
        care_partner = st.radio("Which partner?", ["A", "B"] if is_couple else ["A"], horizontal=True)
        default_age = int(age_a) + 15 if care_partner == "A" else (int(age_b) + 15 if age_b else int(age_a) + 15)
        care_age = st.number_input("Age care event occurs", 50, 105, min(default_age, 100))
        care_amt = st.number_input("Pooled Care Booster income ($/yr, actuarially priced)", 0, 60_000, 15_000, step=1_000)

    sim_death = st.checkbox("Simulate a Partner Death (Year 2 Survivor Reset)", disabled=not is_couple)
    death_partner, death_age, survivor_spend = None, None, None
    if sim_death and is_couple:
        death_partner = st.radio("Which partner passes away?", ["A", "B"], horizontal=True, key="death_partner")
        default_death_age = int(age_a) + 22 if death_partner == "A" else int(age_b) + 22
        death_age = st.number_input("Age at which this occurs", 50, 105, min(default_death_age, 100))
        survivor_spend = st.number_input("New single-person target spend ($/yr)", 15_000, 150_000,
                                          ASFA_DEFAULTS["Comfortable — single"], step=1_000)

    st.divider()
    st.caption(
        "⚠️ Simplification: real Age Pension assessment for a couple where "
        "only one partner is retired & age-eligible is more complex than "
        "shown here (deeming, partnered assessment rules). This prototype "
        "uses a disclosed single-rate approximation for that 'mixed' state — "
        "see the Data Sources tab."
    )

base_kwargs = dict(
    age_a0=int(age_a), retire_a=int(retire_a), balance_a0=float(bal_a), salary_a=float(salary_a),
    is_couple=is_couple, age_b0=int(age_b) if is_couple else None,
    retire_b=int(retire_b) if is_couple else None, balance_b0=float(bal_b) if is_couple else None,
    salary_b=float(salary_b) if is_couple else None,
    other_assets=other_assets, annual_spend=annual_spend, homeowner=homeowner,
    return_rate=return_rate, horizon_age_a=horizon_age_a,
    care_partner=care_partner, care_event_age=care_age, care_booster_annual=care_amt,
    death_partner=death_partner, death_age=death_age, survivor_spend=survivor_spend,
    display_horizon_a=int(horizon_age_a_selected),
    display_horizon_b=int(horizon_age_b_selected) if (is_couple and horizon_age_b_selected is not None) else None,
)
df = project_twin(**base_kwargs)

# Display-only copy: once a partner has passed the horizon THEY (or their
# gender-average default) were told to be projected to, blank their own
# "Age" column here — even though they're still alive and the household
# loop above correctly keeps running further, because the OTHER partner's
# own selected horizon needs those extra years. This only hides that one
# partner's own age/label on rows past their own chosen horizon; it never
# shortens the household simulation itself.
df_display = df.copy()
if is_couple:
    df_display.loc[df_display["Partner A beyond own horizon"], "Age (Partner A)"] = None
    df_display.loc[df_display["Partner B beyond own horizon"], "Age (Partner B)"] = None

tab1, tab2, tab3, tab4, tab5 = st.tabs([
    f"📊 {scope_word} Twin",
    "👤 Individual Cashflows" if is_couple else "👤 Your Cashflow",
    "🤖 LIFE Agent",
    "📄 Underlying data",
    "🗂️ Data sources & coverage",
])

# =============================================================================
# TAB 1 — HOUSEHOLD / INDIVIDUAL TWIN
# =============================================================================
with tab1:
    col1, col2, col3 = st.columns(3)
    col1.metric("Combined starting balance" if is_couple else "Starting balance", f"${bal_a + bal_b:,.0f}")
    col2.metric("Target annual spend (once retired)", f"${annual_spend:,.0f}")
    final_bal = df["Household balance (end of year)"].iloc[-1]
    final_household_age = int(df["Household age"].iloc[-1])
    col3.metric(f"Projected balance at age {final_household_age}", f"${final_bal:,.0f}")

    depletion_rows = df[df["Household balance (end of year)"] <= 0]
    age_label = "household age" if is_couple else "your age"
    if not depletion_rows.empty:
        depletion_age = int(depletion_rows["Household age"].iloc[0])
        shortfall_rows = df[df["Shortfall"] > 0]
        avg_shortfall = shortfall_rows["Shortfall"].mean() if not shortfall_rows.empty else 0.0
        st.error(
            f"⚠️ **Balance depletion projected around {age_label} {depletion_age}.** "
            f"From that point, income relies on the Age Pension alone, leaving an "
            f"average shortfall of ~${avg_shortfall:,.0f}/year against target spend. "
            f"This is the longevity risk our Round 1 submission names as the core "
            f"problem with account-based pensions; the LIFE Agent flags this "
            f"automatically and routes it to authorised advice — it does not decide "
            f"or act on it."
        )
    else:
        st.success(f"✅ Balance projected to remain positive through to {age_label} {final_household_age} under these assumptions.")

    balance_points = df[["Household age", "Household balance"]].rename(columns={"Household age": "Age"})
    balance_points = pd.concat([
        balance_points,
        pd.DataFrame([{"Age": final_household_age + 1, "Household balance": final_bal}]),
    ], ignore_index=True)
    balance_chart = alt.Chart(balance_points).mark_area(opacity=0.35, color="#3b5bdb").encode(
        x=alt.X("Age:Q", title="Household age" if is_couple else "Your age"), y=alt.Y("Household balance:Q", title="Household balance ($)")
    ).properties(height=280, title="Household balance over time")
    st.altair_chart(balance_chart, use_container_width=True)
    st.caption(
        "Balance shown is the household's balance **as at each age** (before that "
        "year's income/drawdown/contributions). Once one partner has passed away, "
        "\"age\" here tracks the surviving partner rather than continuing to count "
        "the age the deceased partner would have reached."
    )

    income_chart = alt.Chart(df.rename(columns={"Household age": "Age"})).transform_fold(
        ["Age Pension", "Care Booster income", "Total income", "Target spend"],
        as_=["Series", "Amount"]
    ).mark_line().encode(x="Age:Q", y="Amount:Q", color="Series:N").properties(
        height=280, title="Income sources vs target spend"
    )
    st.altair_chart(income_chart, use_container_width=True)

    events = df_display[df_display["Event"] != ""]
    if not events.empty:
        st.subheader("Life events simulated")
        st.dataframe(
            events[["Household age", "Age (Partner A)", "Age (Partner B)", "Event", "Household status"]]
                .style.format({"Household age": "{:.0f}", "Age (Partner A)": "{:.0f}", "Age (Partner B)": "{:.0f}"}, na_rep=""),
            hide_index=True, use_container_width=True,
        )

# =============================================================================
# TAB 2 — INDIVIDUAL CASHFLOWS
# =============================================================================
with tab2:
    st.subheader("Each partner's own account — what a member sees today")
    st.caption(
        "This is the view existing funds already show ('my balance'). The "
        "Household Twin (previous tab) doesn't replace it — it adds the "
        "combined household lens on top."
    )

    def render_individual(label, age_col, retire_age, bal_col, contrib_col, wd_col, status_col, closing_bal_col, beyond_col):
        full = df[[age_col, bal_col, contrib_col, wd_col, status_col, closing_bal_col, beyond_col]].copy()
        full = full.rename(columns={age_col: "Age"})

        # This partner's own cashflow view stops at whichever comes first:
        # their death age, OR the age YOU projected them to via their own
        # "Project until ... reach age" slider — not the (possibly longer)
        # number of years the household loop runs for, which is driven by
        # whichever partner's own horizon needs more years.
        died = bool((full[status_col] == "Deceased").any())
        beyond_mask = full[beyond_col].astype(bool)
        stopped_mask = (full[status_col] == "Deceased") | beyond_mask
        alive = full[~stopped_mask].reset_index(drop=True)
        if died:
            # The death-year row's own "Age" is intentionally blanked (it's
            # already treated as post-transfer, like its zeroed balance), so
            # derive the death age from the last alive row + 1 year instead
            # of reading it directly off that row.
            death_row_age = int(alive["Age"].iloc[-1]) + 1 if not alive.empty else None
        else:
            death_row_age = None
        beyond_only = bool(beyond_mask.any()) and not died
        horizon_cutoff_age = int(alive["Age"].iloc[-1]) if (beyond_only and not alive.empty) else None

        sub = alive.drop(columns=[closing_bal_col, beyond_col])

        if died:
            title_suffix = f" · deceased at age {death_row_age}"
        elif beyond_only:
            title_suffix = f" · shown to your selected horizon of age {horizon_cutoff_age}"
        else:
            title_suffix = ""
        st.markdown(f"**{label}** — retiring at age {retire_age}{title_suffix}")
        if died:
            st.caption(
                f"↳ {label} is projected to pass away at age {death_row_age}. Cashflow beyond that "
                "age isn't shown here — the remaining balance transfers to the surviving partner's "
                "own account (see the Household Twin tab for what happens next)."
            )
        elif beyond_only:
            st.caption(
                f"↳ {label}'s own cashflow is shown up to age {horizon_cutoff_age}, the horizon you "
                f"selected for {label} in the sidebar. Nobody has passed away in this scenario — the "
                "Household Twin (previous tab) keeps modelling the household's combined balance "
                "further than this, because your partner's own selected horizon runs longer."
            )

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Starting balance", f"${sub[bal_col].iloc[0]:,.0f}")
        working_years = int((sub[status_col] == "Working").sum())
        c2.metric("Years still contributing", f"{working_years}")
        c3.metric("Balance at retirement (approx.)", f"${sub.loc[sub[status_col]=='Retired', bal_col].iloc[0]:,.0f}"
                  if (sub[status_col] == "Retired").any() else "Retires after horizon")
        final_balance = alive[closing_bal_col].iloc[-1] if not alive.empty else 0.0
        c4.metric("Balance at death" if died else "Final projected balance", f"${final_balance:,.0f}")

        long = sub.melt(id_vars=["Age", status_col], value_vars=[contrib_col, wd_col],
                         var_name="Flow", value_name="Amount")
        long["Flow"] = long["Flow"].replace({contrib_col: "Contribution (in)", wd_col: "Withdrawal (out)"})
        chart = alt.Chart(sub).mark_line(color="#3b5bdb").encode(
            x=alt.X("Age:Q", title="Age"), y=alt.Y(f"{bal_col}:Q", title="Balance ($)"),
        ).properties(height=220, title=f"{label} — balance trajectory")
        flow_chart = alt.Chart(long).mark_bar().encode(
            x=alt.X("Age:O", title="Age"), y=alt.Y("Amount:Q", title="Annual cashflow ($)"),
            color=alt.Color("Flow:N", scale=alt.Scale(range=["#2f9e44", "#e03131"])),
            tooltip=["Age", "Flow", alt.Tooltip("Amount:Q", format="$,.0f")],
        ).properties(height=220, title=f"{label} — contributions vs withdrawals")
        cc1, cc2 = st.columns(2)
        cc1.altair_chart(chart, use_container_width=True)
        cc2.altair_chart(flow_chart, use_container_width=True)

        st.dataframe(
            sub.rename(columns={bal_col: "Balance", contrib_col: "Contribution", wd_col: "Withdrawal", status_col: "Status"})
               .style.format({"Age": "{:.0f}", "Balance": "${:,.0f}", "Contribution": "${:,.0f}", "Withdrawal": "${:,.0f}"}),
            hide_index=True, use_container_width=True, height=280,
        )

    render_individual(partner_a_label, "Age (Partner A)", retire_a, "Partner A balance",
                       "Partner A contribution", "Partner A withdrawal", "Partner A status",
                       "Partner A closing balance", "Partner A beyond own horizon")

    if is_couple:
        st.divider()
        render_individual("Partner B", "Age (Partner B)", retire_b, "Partner B balance",
                           "Partner B contribution", "Partner B withdrawal", "Partner B status",
                           "Partner B closing balance", "Partner B beyond own horizon")

# =============================================================================
# TAB 3 — LIFE AGENT
# =============================================================================
with tab3:
    st.subheader("What the LIFE Agent would tell this member")
    st.info(life_agent_narrative(df, is_couple, int(retire_a), int(retire_b) if is_couple else None))
    st.caption(
        "LIFE only interprets and explains the Twin's own quantified output above — it "
        "does not calculate outcomes itself and cannot approve advice or transactions "
        "(Round 1, Section 5). Rule-based, always available — no API key required."
    )

    st.divider()
    st.subheader("💬 Ask LIFE")
    if not ai_enabled:
        st.warning("Enter a Gemini API key in the sidebar to activate free-form questions.")

    if "life_chat_history" not in st.session_state:
        st.session_state.life_chat_history = []

    for msg in st.session_state.life_chat_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    question = st.chat_input(
        "Ask a question about this household's projection (e.g. \"What happens if Partner B retires 3 years later?\")",
        disabled=not ai_enabled,
    )
    if ai_enabled and question:
        prior_history = list(st.session_state.life_chat_history)
        st.session_state.life_chat_history.append({"role": "user", "content": question})
        with st.spinner("LIFE is interpreting the Twin's output..."):
            answer = life_agent_answer_gemini(
                question, df, is_couple, int(retire_a), int(retire_b) if is_couple else None,
                gemini_api_key, base_kwargs, annual_spend, return_rate, horizon_age_a,
                chat_history=prior_history,
            )
        st.session_state.life_chat_history.append({"role": "assistant", "content": answer})
        # Rerun so the history loop (which runs BEFORE chat_input above) picks
        # up this new turn — that's what keeps the input box pinned after the
        # latest message instead of the new turn appearing below it.
        st.rerun()

    if st.session_state.life_chat_history:
        if st.button("Clear conversation"):
            st.session_state.life_chat_history = []
            st.rerun()

    st.caption(
        "Semi-agentic pattern: LIFE can either rephrase figures the Twin has already "
        "computed, or — for a what-if question — call a sandboxed tool that re-runs "
        "the SAME deterministic Twin engine with different retirement ages, spend, "
        "return, or horizon. It never invents a number itself, and it can't touch "
        "anything outside that one tool (no real account access, no other calculators)."
    )


# =============================================================================
# TAB 4 — UNDERLYING DATA
# =============================================================================
with tab4:
    st.subheader("Household cashflow timeline")
    cashflow_value_vars = ["Age Pension", "Partner A withdrawal", "Care Booster income"]
    if is_couple:
        cashflow_value_vars.insert(2, "Partner B withdrawal")
    cashflow_long = df.rename(columns={"Household age": "Age"}).melt(
        id_vars=["Age"],
        value_vars=cashflow_value_vars,
        var_name="Source", value_name="Amount",
    )
    cashflow_bars = alt.Chart(cashflow_long).mark_bar().encode(
        x=alt.X("Age:O", title="Household age" if is_couple else "Your age"),
        y=alt.Y("Amount:Q", title="Annual cashflow ($)", stack="zero"),
        color=alt.Color("Source:N", legend=alt.Legend(title="Income source")),
        tooltip=["Age", "Source", alt.Tooltip("Amount:Q", format="$,.0f")],
    ).properties(height=320)
    spend_line = alt.Chart(df.rename(columns={"Household age": "Age"})).mark_line(
        color="black", strokeDash=[4, 3]
    ).encode(x="Age:O", y="Target spend:Q")
    st.altair_chart(cashflow_bars + spend_line, use_container_width=True)
    st.caption(
        "Dashed line = target household spend for that year. \"Age\" here tracks "
        "the surviving partner once one partner has passed away, rather than "
        "continuing to age the partner who is no longer alive."
    )

    st.divider()
    st.subheader("Full year-by-year household table")
    display_cols = [
        "Household age", "Age (Partner A)", "Household status",
        "Household balance", "Household balance (end of year)",
        "Age Pension", "Age Pension basis", "Care Booster income",
        "Partner A withdrawal",
        "Total income", "Target spend", "Shortfall", "Event",
    ]
    fmt_cols = {c: "${:,.0f}" for c in [
        "Household balance", "Household balance (end of year)", "Age Pension",
        "Care Booster income", "Partner A withdrawal",
        "Total income", "Target spend", "Shortfall",
    ]}
    fmt_cols["Household age"] = "{:.0f}"
    fmt_cols["Age (Partner A)"] = "{:.0f}"
    if is_couple:
        # Only meaningful (and only non-None) when there's an actual Partner B
        display_cols.insert(2, "Age (Partner B)")
        display_cols.insert(display_cols.index("Partner A withdrawal") + 1, "Partner B withdrawal")
        fmt_cols["Partner B withdrawal"] = "${:,.0f}"
        fmt_cols["Age (Partner B)"] = "{:.0f}"
    st.dataframe(
        df_display[display_cols].style.format(fmt_cols, na_rep=""),
        use_container_width=True, height=500,
    )
    if is_couple:
        st.caption(
            "\"Household age\" is the running timeline used across every chart and "
            "figure in this app. It normally tracks Partner A — but once a partner "
            "passes away (see the Simulate a life event section), it switches to "
            "tracking the surviving partner instead. \"Age (Partner A)\" / \"Age "
            "(Partner B)\" alongside it are each partner's own age, shown blank "
            "once that partner has passed away — OR once that partner has passed "
            "the age YOU projected them to in the sidebar (their own \"Project "
            "until ... reach age\" slider), even though the table keeps running "
            "further whenever the other partner's own selected horizon is longer. "
            "The row count is driven by whichever partner needs more years, but "
            "each partner's own age column only ever shows up to what you asked "
            "to see for them."
        )
    st.caption(
        "Assumptions: ATO minimum drawdown rates by age; Age Pension rates & assets-test "
        "taper effective 20 March 2026 (Services Australia); ASFA Retirement Standard "
        "March quarter 2026; Super Guarantee 12%. Illustrative prototype only — not "
        "licensed financial advice."
    )

# =============================================================================
# TAB 5 — DATA SOURCES & COVERAGE
# =============================================================================
with tab5:
    st.subheader("Data sources & assumptions used in this projection")
    sources_df = pd.DataFrame([
        {"Input": "Age Pension maximum rates", "Value used": "Single $31,223 p.a. · Couple (combined) $47,070 p.a.",
         "Source": "Services Australia", "As at": "20 March 2026"},
        {"Input": "Age Pension assets-test threshold (homeowner)", "Value used": "Single $321,500 · Couple $481,500",
         "Source": "Services Australia", "As at": "20 March 2026"},
        {"Input": "Age Pension assets-test taper", "Value used": "$3/fortnight per $1,000 above threshold (~7.8% p.a.)",
         "Source": "Services Australia", "As at": "20 March 2026"},
        {"Input": "Age Pension eligibility age", "Value used": "67", "Source": "Services Australia", "As at": "Current"},
        {"Input": "Minimum pension drawdown rates", "Value used": "4%–14% by age bracket",
         "Source": "Australian Taxation Office", "As at": "Current ATO schedule"},
        {"Input": "ASFA Retirement Standard budgets", "Value used": "Modest/Comfortable, single/couple (homeowners)",
         "Source": "ASFA Retirement Standard", "As at": "March quarter 2026"},
        {"Input": "Superannuation Guarantee rate", "Value used": "12% (accumulation-phase contributions)",
         "Source": "YAAB IC26 Information Pack background", "As at": "Current"},
        {"Input": "Assumed net investment return", "Value used": "User-adjustable (default 6% p.a.)",
         "Source": "User input — illustrative only", "As at": "N/A"},
        {"Input": "Care Income Booster amount", "Value used": "User-adjustable ($/yr, actuarially priced concept)",
         "Source": "Round 1 submission, Section 4B — illustrative only", "As at": "N/A"},
        {"Input": "Mixed-eligibility Age Pension (one partner retired & 67+, other not)",
         "Value used": "Approximated using single means-test settings — DISCLOSED SIMPLIFICATION",
         "Source": "Prototype design choice — real rules are more complex", "As at": "N/A"},
    ])
    st.dataframe(sources_df, hide_index=True, use_container_width=True)
    st.caption("None of these figures are financial advice and should be re-verified against the live source before any member-facing use.")

    st.divider()
    st.subheader("Round 1 submission → this prototype")
    coverage_df = pd.DataFrame([
        {"Round 1 innovation": "Household Retirement Twin",
         "In this prototype": "Live projection engine combining both partners' balances, Age Pension, "
                               "spending and drawdown into one household cashflow — with each partner able "
                               "to retire in a different year.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Independent retirement ages",
         "In this prototype": "Each partner accumulates (SG contributions) while working and independently "
                               "draws down once retired; household Age Pension only assessed once both are "
                               "retired and age-eligible.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Individual member cashflow ('my balance')",
         "In this prototype": "Dedicated tab showing each partner's own balance, contributions and "
                               "withdrawals — the individual policyholder view existing funds already show.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Care Income Booster (Year 3+)",
         "In this prototype": "Toggle a Care Event for either partner at a chosen age; Twin recalculates "
                               "with pooled income added, no extra balance drawdown.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Survivor Reset (Year 2)",
         "In this prototype": "Toggle a Partner Death for either partner at a chosen age; household switches "
                               "to single-person Age Pension rates & spend, survivor inherits the balance, "
                               "Twin recalculates.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "LIFE Agent (governed, semi-agentic)",
         "In this prototype": "Rule-based narrative always available; optional Gemini-powered free-form Q&A "
                               "gated behind an API key in the sidebar — answers only from the Twin's own "
                               "computed figures, never invents numbers or gives unrestricted advice.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Fund Digital Twin / Fund Risk Copilot",
         "In this prototype": "Fund-level (cash-flow, liquidity, ALM stress testing) — not member-facing, "
                               "so intentionally out of scope for this member-facing demo.",
         "Status": "➖ Out of scope (fund-level, not member-facing)"},
    ])
    st.dataframe(coverage_df, hide_index=True, use_container_width=True)
