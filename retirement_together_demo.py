"""
Retirement Together — Household Retirement Twin (Round 2 Demo)
Team Premium Minds | Actuaries Institute Innovation Challenge 2026 (IC26)

WHAT THIS IS
------------
A working, interactive prototype of the core Year-1 innovation from our Round 1
pitch: the Household Retirement Twin, interpreted for members by a governed
LIFE Agent. It also lets a judge trigger the two "material life events" the
Round 1 submission describes — a Care Event and a Partner Death — to see the
Care Income Booster (Year 3+) and Survivor Reset (Year 2) recalculate the
household's outlook live, exactly as described in Appendix B (Member Journey)
of our submission.

This is a decision-support PROTOTYPE, not a licensed actuarial or financial
advice tool. All projections are deterministic, illustrative, and built on
simplified versions of real Australian rules so the mechanics are transparent
to a judging panel. Every constant below is dated and sourced.

DATA SOURCES (all current as at the 2026 rates period unless noted)
---------------------------------------------------------------------
- Age Pension maximum rates, effective 20 March 2026 (Services Australia)
- Age Pension assets-test lower thresholds & taper rate, effective 20 March
  2026 (Services Australia) — taper is $3 per fortnight per $1,000 of assets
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
"""

import streamlit as st
import pandas as pd
import altair as alt

# NOTE: Google deprecated the old `google-generativeai` package (genai.configure /
# genai.GenerativeModel) in favour of the unified `google-genai` SDK
# (from google import genai; genai.Client(...)). This was the cause of the
# "API key entered but nothing happens" bug — the old client no longer reliably
# authenticates against keys issued for the current API. requirements.txt has
# been updated to install `google-genai` instead.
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
PENSION_MAX_COUPLE_EACH = 23_535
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
    (75, 0.05),   # age 65-74
    (80, 0.06),   # age 75-79
    (85, 0.07),   # age 80-84
    (90, 0.09),   # age 85-89
    (95, 0.11),   # age 90-94
    (999, 0.14),  # age 95+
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


# ---------------------------------------------------------------------------
# 2. THE HOUSEHOLD RETIREMENT TWIN — projection engine
# ---------------------------------------------------------------------------
# This mirrors the "transparent actuarial projection engine" described in our
# Round 1 pitch: it does not decide anything for the member, it deterministically
# projects one scenario at a time so the LIFE Agent has something concrete to
# explain. Two partners' balances stay legally separate for tracking purposes
# but are combined for household income/spending sustainability, exactly as
# described: "each partner's own super, which remains legally individual...
# the innovation is the planning lens."

def age_pension_income(age, assets, is_couple, homeowner=True):
    """Very simplified assets-test estimate of annual Age Pension income."""
    if age < AGE_PENSION_AGE:
        return 0.0
    threshold = ASSETS_THRESHOLD_COUPLE_HOMEOWNER if is_couple else ASSETS_THRESHOLD_SINGLE_HOMEOWNER
    max_rate = PENSION_MAX_COUPLE_COMBINED if is_couple else PENSION_MAX_SINGLE
    if not homeowner:
        threshold += 200_000  # non-homeowners get a higher asset-free area (simplified)
    excess = max(0.0, assets - threshold)
    reduction = excess * ASSETS_TAPER_RATE_PA
    return max(0.0, max_rate - reduction)


def project_household(
    start_age,
    horizon_age,
    balance,
    other_assets,
    annual_spend,
    is_couple,
    homeowner=True,
    return_rate=0.06,
    care_event_age=None,
    care_booster_annual=0,
    survivor_reset_age=None,
    survivor_spend=None,
):
    """
    Runs one deterministic year-by-year household drawdown projection.

    care_event_age / care_booster_annual  -> simulates the Care Income Booster:
        from care_event_age onward, an actuarially priced pooled benefit adds
        extra income WITHOUT drawing down the household balance further.

    survivor_reset_age -> simulates a partner death:
        from that age onward, the household becomes a single-person household.
        Age Pension recalculates on single rates/thresholds, and spending
        drops to survivor_spend (the Twin's new single-person default).
    """
    rows = []
    bal = balance
    couple_now = is_couple
    spend = annual_spend

    for age in range(start_age, horizon_age + 1):
        opening_balance = bal  # balance as at the START of this age — used for
                                # this year's pension/drawdown calc, and for
                                # reporting "balance at age X" so it matches the
                                # household's actual starting balance input.

        # --- Survivor Reset trigger --------------------------------------
        event_note = ""
        if survivor_reset_age is not None and age == survivor_reset_age:
            couple_now = False
            if survivor_spend is not None:
                spend = survivor_spend
            event_note = "Survivor Reset triggered"

        # --- Care Income Booster trigger -----------------------------------
        care_income = 0.0
        if care_event_age is not None and age >= care_event_age:
            care_income = care_booster_annual
            if age == care_event_age:
                event_note = (event_note + " + Care Booster triggered").strip(" +")

        pension = age_pension_income(age, opening_balance + other_assets, couple_now, homeowner)
        gross_income_available = pension + care_income

        gap = max(0.0, spend - gross_income_available)
        min_draw = opening_balance * min_drawdown_rate(age)
        withdrawal = min(opening_balance, max(min_draw, gap))

        closing_balance = max(0.0, opening_balance - withdrawal)
        closing_balance = closing_balance * (1 + return_rate) if closing_balance > 0 else 0.0
        bal = closing_balance  # carried into next iteration's opening balance

        total_income = pension + care_income + withdrawal
        shortfall = max(0.0, spend - total_income)

        rows.append({
            "Age": age,
            "Household balance": opening_balance,          # balance AT this age (start of year)
            "Household balance (end of year)": closing_balance,  # after this year's drawdown + growth
            "Age Pension": pension,
            "Care Booster income": care_income,
            "Super withdrawal": withdrawal,
            "Total income": total_income,
            "Target spend": spend,
            "Shortfall": shortfall,
            "Household status": "Couple" if couple_now else "Single (survivor)",
            "Event": event_note,
        })

    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 3. THE LIFE AGENT — governed, rule-based narrative interpreter
# ---------------------------------------------------------------------------
# Per our Round 1 pitch: "LIFE interprets the context, calls only approved
# actuarial scenarios, and explains the quantified effect in plain language.
# It cannot perform unrestricted financial advice." This function is that
# governed interface: it only ever describes the Twin's own output, in plain
# language, and explicitly flags when a case should route to authorised advice.

def life_agent_narrative(df: pd.DataFrame, is_couple: bool) -> str:
    depletion = df[df["Household balance (end of year)"] <= 0]
    first_shortfall = df[df["Shortfall"] > 0]

    lines = []
    household_word = "household" if is_couple else "retirement"

    if depletion.empty:
        last_age = int(df["Age"].max())
        lines.append(
            f"Your {household_word} balance is projected to remain positive through "
            f"to age {last_age} under these assumptions."
        )
    else:
        depletion_age = int(depletion["Age"].iloc[0])
        lines.append(
            f"⚠️ Under these assumptions, your {household_word} balance is projected to "
            f"be exhausted at around age {depletion_age}. From that point, income would "
            f"rely on the Age Pension alone unless spending, retirement age, or "
            f"contributions change."
        )

    if not first_shortfall.empty:
        gap_age = int(first_shortfall["Age"].iloc[0])
        avg_gap = first_shortfall["Shortfall"].mean()
        lines.append(
            f"From around age {gap_age}, projected income falls short of your target "
            f"spending by an average of ~${avg_gap:,.0f}/year in years where a gap occurs."
        )

    events = df[df["Event"] != ""]
    for _, row in events.iterrows():
        lines.append(f"At age {int(row['Age'])}: {row['Event']}. The Twin has recalculated "
                      f"the household outlook from this point forward.")

    if not depletion.empty or not first_shortfall.empty:
        lines.append(
            "This looks like a material change to your retirement outlook. "
            "I've quantified the effect above — for a decision on contributions, "
            "drawdown strategy, or insurance, this should be routed to authorised "
            "financial advice or a licensed adviser."
        )

    return "\n\n".join(lines)


def life_agent_narrative_gemini(df: pd.DataFrame, is_couple: bool, api_key: str) -> str:
    """
    LIFE Agent narration via Gemini — SEMI-AGENTIC pattern, not autonomous.

    Gemini is given ONLY the already-computed facts (via the rule-based
    narrative + key figures below) and asked to phrase them for a member.
    It is never asked to calculate anything, decide anything, or take any
    action — it cannot see raw account data beyond what's summarised here,
    and it has no tool access. This mirrors "LIFE interprets the context...
    and explains the quantified effect in plain language. It cannot perform
    unrestricted financial advice or approve high-impact transactions."
    """
    if not GEMINI_AVAILABLE:
        return "google-genai is not installed — falling back to the rule-based narrative.\n\n" + life_agent_narrative(df, is_couple)

    base_facts = life_agent_narrative(df, is_couple)  # ground truth, computed deterministically
    final_balance = df["Household balance (end of year)"].iloc[-1]
    horizon = int(df["Age"].max())

    prompt = f"""You are LIFE, a governed interpreter agent for a superannuation fund's
Household Retirement Twin. You NEVER invent numbers and you NEVER give financial
advice or product recommendations. You only rephrase the facts given to you below
in warm, plain, member-facing language (max ~150 words), and end by restating that
anything material should go to authorised advice or a human.

Household type: {"couple" if is_couple else "single"}
Projected balance at age {horizon}: ${final_balance:,.0f}

Computed facts (do not contradict or add to these):
{base_facts}

Write the member-facing explanation now."""

    if not api_key or not api_key.strip():
        return "Please enter a Gemini API key above (or turn the toggle off).\n\n" + base_facts

    try:
        client = genai.Client(api_key=api_key.strip())
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
        )
        text = getattr(response, "text", None)
        if not text:
            return "(Gemini returned an empty response — falling back to the rule-based narrative.)\n\n" + base_facts
        return text
    except Exception as e:
        # Surface the real error so it's obvious whether it's a bad key, quota,
        # or model-name issue, rather than failing silently.
        return f"⚠️ Gemini call failed: {e}\n\nFalling back to the rule-based narrative:\n\n{base_facts}"


# ---------------------------------------------------------------------------
# 4. STREAMLIT APP
# ---------------------------------------------------------------------------

st.set_page_config(page_title="Retirement Together — Household Twin", layout="wide")

st.title("🏠 Retirement Together — Household Retirement Twin")
st.caption(
    "Team Premium Minds · IC26 Round 2 prototype · illustrative only, not financial advice"
)

with st.sidebar:
    st.header("1. Household setup")
    is_couple = st.toggle("Planning as a couple (Household Twin)", value=True)

    st.subheader("Partner A")
    age_a = st.number_input("Current age", 45, 80, 62, key="age_a")
    retire_a = st.number_input("Retirement age", 55, 75, 65, key="retire_a")
    bal_a = st.number_input("Super balance ($)", 0, 5_000_000, 380_000, step=10_000, key="bal_a")

    bal_b = 0
    if is_couple:
        st.subheader("Partner B")
        age_b = st.number_input("Current age", 45, 80, 60, key="age_b")
        bal_b = st.number_input("Super balance ($)", 0, 5_000_000, 260_000, step=10_000, key="bal_b")

    st.subheader("Household")
    other_assets = st.number_input("Other assessable assets ($, excl. home)", 0, 2_000_000, 40_000, step=5_000)
    homeowner = st.checkbox("Own home outright", value=True)
    return_rate = st.slider("Assumed net investment return (p.a.)", 0.02, 0.09, 0.06, 0.005)
    horizon_age = st.slider("Project to age", 80, 100, 92)

    st.subheader("Target lifestyle (ASFA Retirement Standard, Mar-Q 2026)")
    default_key = ("Comfortable — couple" if is_couple else "Comfortable — single")
    lifestyle = st.selectbox("Default spending preset", list(ASFA_DEFAULTS.keys()),
                              index=list(ASFA_DEFAULTS.keys()).index(default_key))
    annual_spend = st.number_input("Target annual household spend ($)", 20_000, 200_000,
                                    ASFA_DEFAULTS[lifestyle], step=1_000)

    st.divider()
    st.header("2. Simulate a life event")
    st.caption("Mirrors the Member Journey in our Round 1 Appendix B")
    sim_care = st.checkbox("Simulate a Care Event (Year 3+ Care Income Booster)")
    care_age = None
    care_amt = 0
    if sim_care:
        care_age = st.number_input("Age care event occurs", int(age_a), horizon_age, min(78, horizon_age))
        care_amt = st.number_input("Pooled Care Booster income ($/yr, actuarially priced)", 0, 60_000, 15_000, step=1_000)

    sim_death = st.checkbox("Simulate a Partner Death (Year 2 Survivor Reset)", disabled=not is_couple)
    death_age = None
    survivor_spend = None
    if sim_death and is_couple:
        death_age = st.number_input("Age Partner A becomes a single household", int(age_a), horizon_age, min(80, horizon_age))
        survivor_spend = st.number_input("New single-person target spend ($/yr)", 15_000, 150_000,
                                          ASFA_DEFAULTS["Comfortable — single"], step=1_000)

start_age = int(age_a)
total_balance = bal_a + bal_b

df = project_household(
    start_age=start_age,
    horizon_age=horizon_age,
    balance=total_balance,
    other_assets=other_assets,
    annual_spend=annual_spend,
    is_couple=is_couple,
    homeowner=homeowner,
    return_rate=return_rate,
    care_event_age=care_age,
    care_booster_annual=care_amt,
    survivor_reset_age=death_age,
    survivor_spend=survivor_spend,
)

tab1, tab2, tab3, tab4 = st.tabs([
    "📊 Household Retirement Twin",
    "🤖 LIFE Agent explanation",
    "📄 Underlying data",
    "🗂️ Data sources & model coverage",
])

with tab1:
    col1, col2, col3 = st.columns(3)
    col1.metric("Combined starting balance", f"${total_balance:,.0f}")
    col2.metric("Target annual spend", f"${annual_spend:,.0f}")
    final_bal = df["Household balance (end of year)"].iloc[-1]
    col3.metric(f"Projected balance at age {horizon_age}", f"${final_bal:,.0f}")

    # --- Depletion alert -----------------------------------------------------
    # Uses the same end-of-year depletion test as the LIFE Agent narrative
    # (tab 2), so both surfaces always agree on when the balance runs out.
    depletion_rows = df[df["Household balance (end of year)"] <= 0]
    if not depletion_rows.empty:
        depletion_age = int(depletion_rows["Age"].iloc[0])
        shortfall_rows = df[df["Shortfall"] > 0]
        avg_shortfall = shortfall_rows["Shortfall"].mean() if not shortfall_rows.empty else 0.0
        st.error(
            f"⚠️ **Balance depletion projected around age {depletion_age}.** "
            f"The account-based pension runs out during that year — from age "
            f"{depletion_age + 1} onward, income relies on the Age Pension alone, "
            f"leaving an average shortfall of ~${avg_shortfall:,.0f}/year against "
            f"the target spend. This is the longevity risk our Round 1 submission "
            f"names as the core problem with account-based pensions; the LIFE Agent "
            f"(next tab) flags this automatically and routes it to authorised advice — "
            f"it does not decide or act on it."
        )
    else:
        st.success(
            f"✅ Balance projected to remain positive through to age {horizon_age} "
            f"under these assumptions."
        )

    # "Household balance" is reported at the START of each age (so age start_age
    # correctly shows the combined starting balance above). We append one extra
    # point for the balance AFTER the final simulated year, so the chart's
    # right-hand edge matches the "Projected balance" metric exactly.
    balance_points = df[["Age", "Household balance"]].copy()
    balance_points = pd.concat([
        balance_points,
        pd.DataFrame([{"Age": horizon_age + 1, "Household balance": final_bal}]),
    ], ignore_index=True)

    balance_chart = alt.Chart(balance_points).mark_area(opacity=0.35, color="#3b5bdb").encode(
        x=alt.X("Age:Q", title="Age"), y=alt.Y("Household balance:Q", title="Household balance ($)")
    ).properties(height=280, title="Household balance over time")

    income_chart = alt.Chart(df).transform_fold(
        ["Age Pension", "Super withdrawal", "Care Booster income", "Target spend"],
        as_=["Series", "Amount"]
    ).mark_line().encode(
        x="Age:Q", y="Amount:Q", color="Series:N"
    ).properties(height=280, title="Income sources vs target spend")

    st.altair_chart(balance_chart, use_container_width=True)
    st.caption(
        f"Balance shown is the household's balance **as at each age** (before that "
        f"year's income/drawdown). The right-hand edge (age {horizon_age + 1}) shows "
        f"the balance after the final simulated year, matching the metric above."
    )
    st.altair_chart(income_chart, use_container_width=True)

    events = df[df["Event"] != ""]
    if not events.empty:
        st.subheader("Life events simulated")
        st.dataframe(events[["Age", "Event", "Household status"]], hide_index=True, use_container_width=True)


with tab2:
    st.subheader("What the LIFE Agent would tell this member")

    use_gemini = st.toggle("Use Gemini to phrase this explanation (semi-agentic — figures still computed by the Twin, not by Gemini)",
                            value=False, disabled=not GEMINI_AVAILABLE)
    if not GEMINI_AVAILABLE:
        st.caption("Install `google-genai` (see requirements.txt) to enable this.")

    if use_gemini:
        api_key = st.text_input("Gemini API key", type="password")
        if api_key:
            with st.spinner("LIFE is interpreting the Twin's output..."):
                st.info(life_agent_narrative_gemini(df, is_couple, api_key))
        else:
            st.warning("Enter a Gemini API key above, or turn the toggle off to use the rule-based narrative.")
    else:
        st.info(life_agent_narrative(df, is_couple))

    st.caption(
        "LIFE only interprets and explains the Twin's own quantified output above — it does "
        "not calculate outcomes itself and cannot approve advice or transactions (Round 1, "
        "Section 5). This is a governed, semi-agentic pattern: bounded to pre-approved "
        "scenarios, not an autonomous agent."
    )

with tab3:
    st.subheader("Cashflow timeline")
    st.caption(
        "Each year's income stacked by source, against the household's target spend — "
        "this is the year-by-year cashflow the table below is built from."
    )

    cashflow_long = df.melt(
        id_vars=["Age"],
        value_vars=["Age Pension", "Super withdrawal", "Care Booster income"],
        var_name="Source", value_name="Amount",
    )
    cashflow_bars = alt.Chart(cashflow_long).mark_bar().encode(
        x=alt.X("Age:O", title="Age"),
        y=alt.Y("Amount:Q", title="Annual cashflow ($)", stack="zero"),
        color=alt.Color("Source:N", legend=alt.Legend(title="Income source")),
        tooltip=["Age", "Source", alt.Tooltip("Amount:Q", format="$,.0f")],
    ).properties(height=320)

    spend_line = alt.Chart(df).mark_line(color="black", strokeDash=[4, 3]).encode(
        x="Age:O", y="Target spend:Q",
        tooltip=["Age", alt.Tooltip("Target spend:Q", format="$,.0f")],
    )

    st.altair_chart(cashflow_bars + spend_line, use_container_width=True)
    st.caption("Dashed line = target household spend for that year.")

    st.divider()
    st.subheader("Full year-by-year table")
    st.caption(
        "**Household balance** = balance as at the start of that age. "
        "**Household balance (end of year)** = balance after that year's Age Pension, "
        "Care Booster income, super withdrawal, and investment growth are applied — "
        "this feeds directly into next row's starting balance."
    )
    display_cols = [
        "Age", "Household balance", "Household balance (end of year)",
        "Age Pension", "Care Booster income", "Super withdrawal",
        "Total income", "Target spend", "Shortfall", "Household status", "Event",
    ]
    st.dataframe(df[display_cols].style.format({
        "Household balance": "${:,.0f}", "Household balance (end of year)": "${:,.0f}",
        "Age Pension": "${:,.0f}", "Care Booster income": "${:,.0f}", "Super withdrawal": "${:,.0f}",
        "Total income": "${:,.0f}", "Target spend": "${:,.0f}", "Shortfall": "${:,.0f}",
    }), use_container_width=True, height=500)
    st.caption(
        "Assumptions: ATO minimum drawdown rates by age; Age Pension rates & assets-test "
        "taper effective 20 March 2026 (Services Australia); ASFA Retirement Standard "
        "March quarter 2026. Illustrative prototype only — not licensed financial advice."
    )

with tab4:
    st.subheader("Data sources & assumptions used in this projection")
    st.caption(
        "Every constant in the Household Retirement Twin engine is dated and sourced — "
        "nothing here is invented or estimated by an AI model."
    )

    sources_df = pd.DataFrame([
        {"Input": "Age Pension maximum rates", "Value used": "Single $31,223 p.a. · Couple (combined) $47,070 p.a.",
         "Source": "Services Australia", "As at": "20 March 2026"},
        {"Input": "Age Pension assets-test threshold (homeowner)", "Value used": "Single $321,500 · Couple $481,500",
         "Source": "Services Australia", "As at": "20 March 2026"},
        {"Input": "Age Pension assets-test taper", "Value used": "$3/fortnight per $1,000 above threshold (~7.8% p.a.)",
         "Source": "Services Australia", "As at": "20 March 2026"},
        {"Input": "Age Pension eligibility age", "Value used": "67",
         "Source": "Services Australia", "As at": "Current"},
        {"Input": "Minimum pension drawdown rates", "Value used": "4%–14% by age bracket",
         "Source": "Australian Taxation Office", "As at": "Current ATO schedule"},
        {"Input": "ASFA Retirement Standard budgets", "Value used": "Modest/Comfortable, single/couple (homeowners)",
         "Source": "ASFA Retirement Standard", "As at": "March quarter 2026"},
        {"Input": "Superannuation Guarantee rate", "Value used": "12%",
         "Source": "YAAB IC26 Information Pack background", "As at": "Current"},
        {"Input": "Assumed net investment return", "Value used": "User-adjustable (default 6% p.a.)",
         "Source": "User input — illustrative only", "As at": "N/A"},
        {"Input": "Care Income Booster amount", "Value used": "User-adjustable ($/yr, actuarially priced concept)",
         "Source": "Round 1 submission, Section 4B — illustrative only", "As at": "N/A"},
    ])
    st.dataframe(sources_df, hide_index=True, use_container_width=True)
    st.caption(
        "None of these figures are financial advice and should be re-verified against the "
        "live government/ASFA source before any member-facing use."
    )

    st.divider()
    st.subheader("Round 1 submission → this prototype")
    st.caption("What each Round 1 innovation maps to in this working demo, and what's out of scope by design.")

    coverage_df = pd.DataFrame([
        {"Round 1 innovation": "Household Retirement Twin",
         "In this prototype": "Live projection engine — combines both partners' balances, "
                               "Age Pension, spending, drawdown into one household cashflow.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Care Income Booster (Year 3+)",
         "In this prototype": "Toggle a Care Event at a chosen age; Twin recalculates with "
                               "pooled income added, no extra balance drawdown.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Survivor Reset (Year 2)",
         "In this prototype": "Toggle a Partner Death at a chosen age; household switches to "
                               "single-person Age Pension rates & spend, Twin recalculates.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "LIFE Agent (governed, semi-agentic)",
         "In this prototype": "Explains the Twin's own computed output in plain language; "
                               "rule-based by default, optional Gemini narration. Never "
                               "calculates or approves anything — flags material changes to "
                               "authorised advice.",
         "Status": "✅ Implemented"},
        {"Round 1 innovation": "Fund Digital Twin / Fund Risk Copilot",
         "In this prototype": "Fund-level (cash-flow, liquidity, ALM stress testing) — not "
                               "member-facing, so intentionally out of scope for this demo.",
         "Status": "➖ Out of scope (fund-level, not member-facing)"},
    ])
    st.dataframe(coverage_df, hide_index=True, use_container_width=True)
    st.caption(
        "This addresses the Round 1 panel feedback to demonstrate how members would interact "
        "with the innovations and how the solution operates through key retirement life events: "
        "use the sidebar toggles to trigger a Care Event or Partner Death and watch the Twin, "
        "chart, and LIFE Agent explanation update live."
    )
