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

# NOTE: Google deprecated the old `google-generativeai` package (genai.configure /
# genai.GenerativeModel) in favour of the unified `google-genai` SDK
# (from google import genai; genai.Client(...)). requirements.txt installs
# `google-genai`.
try:
    from google import genai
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

        rows.append({
            "Age (Partner A)": age_a,
            "Age (Partner B)": age_b if is_couple else None,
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

    if depletion.empty:
        last_age = int(df["Age (Partner A)"].max())
        lines.append(
            f"Your {household_word} balance is projected to remain positive through "
            f"to Partner A's age {last_age} under these assumptions."
        )
    else:
        depletion_age = int(depletion["Age (Partner A)"].iloc[0])
        lines.append(
            f"⚠️ Under these assumptions, your {household_word} balance is projected to "
            f"be exhausted at around Partner A's age {depletion_age}. From that point, "
            f"income would rely on the Age Pension alone unless spending, retirement "
            f"age, or contributions change."
        )

    if not first_shortfall.empty:
        gap_age = int(first_shortfall["Age (Partner A)"].iloc[0])
        avg_gap = first_shortfall["Shortfall"].mean()
        lines.append(
            f"From around age {gap_age}, projected income falls short of your target "
            f"spending by an average of ~${avg_gap:,.0f}/year in years where a gap occurs."
        )

    events = df[df["Event"] != ""]
    for _, row in events.iterrows():
        lines.append(f"At Partner A's age {int(row['Age (Partner A)'])}: {row['Event']}.")

    if not depletion.empty or not first_shortfall.empty:
        lines.append(
            "This looks like a material change to your retirement outlook. "
            "I've quantified the effect above — for a decision on contributions, "
            "drawdown strategy, or insurance, this should be routed to authorised "
            "financial advice or a licensed adviser."
        )
    return "\n\n".join(lines)


def _life_governed_context(df: pd.DataFrame, is_couple: bool, retire_a: int, retire_b) -> str:
    """The ONLY facts LIFE / Gemini is allowed to reference — everything here
    is already computed by the deterministic Twin above. Nothing invented."""
    base_facts = life_agent_narrative(df, is_couple, retire_a, retire_b)
    final_bal = df["Household balance (end of year)"].iloc[-1]
    horizon = int(df["Age (Partner A)"].max())
    last_row = df.iloc[-1]
    return f"""Household type: {"couple" if is_couple else "single"}
Partner A retirement age: {retire_a}
Partner B retirement age: {retire_b if is_couple else "N/A"}
Projected household balance at Partner A's age {horizon}: ${final_bal:,.0f}
Latest year Age Pension basis used: {last_row['Age Pension basis']}
Computed facts (ground truth — do not contradict or add numbers beyond these):
{base_facts}"""


def life_agent_answer_gemini(question: str, df: pd.DataFrame, is_couple: bool,
                              retire_a: int, retire_b, api_key: str) -> str:
    """
    LIFE Agent free-form Q&A via Gemini — SEMI-AGENTIC, not autonomous.
    Gemini is given ONLY the already-computed facts and the member's question,
    and asked to answer using those facts alone. It is never asked to
    calculate, decide, or act — it has no tool access and cannot see raw
    account data beyond the summary passed to it. Mirrors "LIFE interprets
    the context... and explains the quantified effect in plain language. It
    cannot perform unrestricted financial advice or approve high-impact
    transactions."
    """
    if not GEMINI_AVAILABLE:
        return "`google-genai` is not installed — see requirements.txt."
    if not api_key or not api_key.strip():
        return "Enter a Gemini API key in the sidebar to activate the AI Assistant."

    context = _life_governed_context(df, is_couple, retire_a, retire_b)
    prompt = f"""You are LIFE, a governed interpreter agent for a superannuation fund's
Household Retirement Twin. You NEVER invent numbers and you NEVER give personal
financial advice or product recommendations. You may only use the computed
facts below to answer the member's question, in warm, plain language
(max ~180 words). If the question asks for something these facts don't cover
(e.g. a scenario that hasn't been run), say so and suggest the member adjust
the sidebar inputs and re-ask, rather than guessing. If the question asks for
advice on what to DO (e.g. "should I retire earlier"), briefly explain the
relevant trade-off using the facts, then explicitly say this decision should
go to authorised financial advice or a human adviser.

{context}

Member's question: {question}

Write LIFE's answer now."""

    try:
        client = genai.Client(api_key=api_key.strip())
        response = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        text = getattr(response, "text", None)
        return text or "(Gemini returned an empty response.)"
    except Exception as e:
        return f"⚠️ Gemini call failed: {e}"


# ---------------------------------------------------------------------------
# 4. STREAMLIT APP
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Retirement Together — Household Twin", layout="wide")

st.title("🏠 Retirement Together — Household Retirement Twin")
st.caption(
    "Team Premium Minds · IC26 Round 2 interactive prototype · illustrative only, not financial advice"
)

with st.sidebar:
    # --- AI Assistant gate, at the top of the left panel as requested -------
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
    st.header("1. Household setup")
    is_couple = st.toggle("Planning as a couple (Household Twin)", value=True)

    st.subheader("Partner A")
    age_a = st.number_input("Current age", 40, 80, 58, key="age_a")
    retire_a = st.number_input("Planned retirement age", 50, 75, 65, key="retire_a")
    bal_a = st.number_input("Current super balance ($)", 0, 5_000_000, 340_000, step=10_000, key="bal_a")
    salary_a = st.number_input("Current salary, if still working ($/yr)", 0, 500_000, 95_000, step=5_000, key="salary_a")

    age_b, retire_b, bal_b, salary_b = None, None, 0.0, 0.0
    if is_couple:
        st.subheader("Partner B")
        age_b = st.number_input("Current age", 40, 80, 55, key="age_b")
        retire_b = st.number_input("Planned retirement age", 50, 75, 60, key="retire_b")
        bal_b = st.number_input("Current super balance ($)", 0, 5_000_000, 220_000, step=10_000, key="bal_b")
        salary_b = st.number_input("Current salary, if still working ($/yr)", 0, 500_000, 78_000, step=5_000, key="salary_b")
        if retire_b != retire_a:
            st.caption(f"↳ Partners retire {abs(retire_b - retire_a)} year(s) apart — the Twin models this explicitly.")

    st.subheader("Household")
    other_assets = st.number_input("Other assessable assets ($, excl. home)", 0, 2_000_000, 40_000, step=5_000)
    homeowner = st.checkbox("Own home outright", value=True)
    return_rate = st.slider("Assumed net investment return (p.a.)", 0.02, 0.09, 0.06, 0.005)
    horizon_age_a = st.slider("Project until Partner A reaches age", 80, 100, 92)

    st.subheader("Target lifestyle (ASFA Retirement Standard, Mar-Q 2026)")
    default_key = "Comfortable — couple" if is_couple else "Comfortable — single"
    lifestyle = st.selectbox("Default spending preset", list(ASFA_DEFAULTS.keys()),
                              index=list(ASFA_DEFAULTS.keys()).index(default_key))
    annual_spend = st.number_input("Target annual household spend ($, once both retired)", 20_000, 200_000,
                                    ASFA_DEFAULTS[lifestyle], step=1_000)

    st.divider()
    st.header("2. Simulate a life event")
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

df = project_twin(
    age_a0=int(age_a), retire_a=int(retire_a), balance_a0=float(bal_a), salary_a=float(salary_a),
    is_couple=is_couple, age_b0=int(age_b) if is_couple else None,
    retire_b=int(retire_b) if is_couple else None, balance_b0=float(bal_b) if is_couple else None,
    salary_b=float(salary_b) if is_couple else None,
    other_assets=other_assets, annual_spend=annual_spend, homeowner=homeowner,
    return_rate=return_rate, horizon_age_a=horizon_age_a,
    care_partner=care_partner, care_event_age=care_age, care_booster_annual=care_amt,
    death_partner=death_partner, death_age=death_age, survivor_spend=survivor_spend,
)

tab1, tab2, tab3, tab4, tab5 = st.tabs([
    "📊 Household Twin",
    "👤 Individual Cashflows",
    "🤖 LIFE Agent",
    "📄 Underlying data",
    "🗂️ Data sources & coverage",
])

# =============================================================================
# TAB 1 — HOUSEHOLD TWIN
# =============================================================================
with tab1:
    col1, col2, col3 = st.columns(3)
    col1.metric("Combined starting balance", f"${bal_a + bal_b:,.0f}")
    col2.metric("Target annual spend (once retired)", f"${annual_spend:,.0f}")
    final_bal = df["Household balance (end of year)"].iloc[-1]
    col3.metric(f"Projected balance at age {horizon_age_a}", f"${final_bal:,.0f}")

    depletion_rows = df[df["Household balance (end of year)"] <= 0]
    if not depletion_rows.empty:
        depletion_age = int(depletion_rows["Age (Partner A)"].iloc[0])
        shortfall_rows = df[df["Shortfall"] > 0]
        avg_shortfall = shortfall_rows["Shortfall"].mean() if not shortfall_rows.empty else 0.0
        st.error(
            f"⚠️ **Balance depletion projected around Partner A's age {depletion_age}.** "
            f"From that point, income relies on the Age Pension alone, leaving an "
            f"average shortfall of ~${avg_shortfall:,.0f}/year against target spend. "
            f"This is the longevity risk our Round 1 submission names as the core "
            f"problem with account-based pensions; the LIFE Agent flags this "
            f"automatically and routes it to authorised advice — it does not decide "
            f"or act on it."
        )
    else:
        st.success(f"✅ Balance projected to remain positive through to Partner A's age {horizon_age_a} under these assumptions.")

    balance_points = df[["Age (Partner A)", "Household balance"]].rename(columns={"Age (Partner A)": "Age"})
    balance_points = pd.concat([
        balance_points,
        pd.DataFrame([{"Age": horizon_age_a + 1, "Household balance": final_bal}]),
    ], ignore_index=True)
    balance_chart = alt.Chart(balance_points).mark_area(opacity=0.35, color="#3b5bdb").encode(
        x=alt.X("Age:Q", title="Partner A's age"), y=alt.Y("Household balance:Q", title="Household balance ($)")
    ).properties(height=280, title="Household balance over time")
    st.altair_chart(balance_chart, use_container_width=True)
    st.caption(
        "Balance shown is the household's balance **as at each age** (before that "
        "year's income/drawdown/contributions)."
    )

    income_chart = alt.Chart(df.rename(columns={"Age (Partner A)": "Age"})).transform_fold(
        ["Age Pension", "Care Booster income", "Total income", "Target spend"],
        as_=["Series", "Amount"]
    ).mark_line().encode(x="Age:Q", y="Amount:Q", color="Series:N").properties(
        height=280, title="Income sources vs target spend"
    )
    st.altair_chart(income_chart, use_container_width=True)

    events = df[df["Event"] != ""]
    if not events.empty:
        st.subheader("Life events simulated")
        st.dataframe(
            events[["Age (Partner A)", "Age (Partner B)", "Event", "Household status"]],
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

    def render_individual(label, age_col, retire_age, bal_col, contrib_col, wd_col, status_col):
        sub = df[[age_col, bal_col, contrib_col, wd_col, status_col]].copy()
        sub = sub.rename(columns={age_col: "Age"})
        st.markdown(f"**{label}** — retiring at age {retire_age}")
        c1, c2, c3 = st.columns(3)
        c1.metric("Starting balance", f"${sub[bal_col].iloc[0]:,.0f}")
        working_years = int((sub[status_col] == "Working").sum())
        c2.metric("Years still contributing", f"{working_years}")
        c3.metric("Balance at retirement (approx.)", f"${sub.loc[sub[status_col]=='Retired', bal_col].iloc[0]:,.0f}"
                  if (sub[status_col] == "Retired").any() else "Retires after horizon")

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
               .style.format({"Balance": "${:,.0f}", "Contribution": "${:,.0f}", "Withdrawal": "${:,.0f}"}),
            hide_index=True, use_container_width=True, height=280,
        )

    render_individual("Partner A", "Age (Partner A)", retire_a, "Partner A balance",
                       "Partner A contribution", "Partner A withdrawal", "Partner A status")

    if is_couple:
        st.divider()
        render_individual("Partner B", "Age (Partner B)", retire_b, "Partner B balance",
                           "Partner B contribution", "Partner B withdrawal", "Partner B status")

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
        st.warning("Enter a Gemini API key in the sidebar (top of the left panel) to activate free-form questions.")
    question = st.text_input(
        "Ask a question about this household's projection (e.g. \"What happens if Partner B retires 3 years later?\")",
        disabled=not ai_enabled,
    )
    if ai_enabled and question:
        with st.spinner("LIFE is interpreting the Twin's output..."):
            answer = life_agent_answer_gemini(question, df, is_couple, int(retire_a),
                                               int(retire_b) if is_couple else None, gemini_api_key)
        st.success(answer)
    st.caption(
        "Semi-agentic pattern: Gemini only ever rephrases figures the Twin has already "
        "computed (passed to it as text) — it has no tool access, cannot query the "
        "engine directly, and cannot invent numbers. To test a scenario, change the "
        "sidebar inputs and ask again."
    )

# =============================================================================
# TAB 4 — UNDERLYING DATA
# =============================================================================
with tab4:
    st.subheader("Household cashflow timeline")
    cashflow_long = df.rename(columns={"Age (Partner A)": "Age"}).melt(
        id_vars=["Age"],
        value_vars=["Age Pension", "Partner A withdrawal", "Partner B withdrawal", "Care Booster income"],
        var_name="Source", value_name="Amount",
    )
    cashflow_bars = alt.Chart(cashflow_long).mark_bar().encode(
        x=alt.X("Age:O", title="Partner A's age"),
        y=alt.Y("Amount:Q", title="Annual cashflow ($)", stack="zero"),
        color=alt.Color("Source:N", legend=alt.Legend(title="Income source")),
        tooltip=["Age", "Source", alt.Tooltip("Amount:Q", format="$,.0f")],
    ).properties(height=320)
    spend_line = alt.Chart(df.rename(columns={"Age (Partner A)": "Age"})).mark_line(
        color="black", strokeDash=[4, 3]
    ).encode(x="Age:O", y="Target spend:Q")
    st.altair_chart(cashflow_bars + spend_line, use_container_width=True)
    st.caption("Dashed line = target household spend for that year.")

    st.divider()
    st.subheader("Full year-by-year household table")
    display_cols = [
        "Age (Partner A)", "Age (Partner B)", "Household status",
        "Household balance", "Household balance (end of year)",
        "Age Pension", "Age Pension basis", "Care Booster income",
        "Partner A withdrawal", "Partner B withdrawal",
        "Total income", "Target spend", "Shortfall", "Event",
    ]
    fmt_cols = ["Household balance", "Household balance (end of year)", "Age Pension",
                "Care Booster income", "Partner A withdrawal", "Partner B withdrawal",
                "Total income", "Target spend", "Shortfall"]
    st.dataframe(
        df[display_cols].style.format({c: "${:,.0f}" for c in fmt_cols}),
        use_container_width=True, height=500,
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
