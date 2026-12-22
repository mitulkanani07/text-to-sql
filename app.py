"""Streamlit UI: ask a finance question in plain English, get SQL, a table and a chart.

    streamlit run app.py
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from core import charts
from core.config import ROOT, get_settings
from core.engine import Engine, PipelineOptions

st.set_page_config(page_title="Text-to-SQL Finance Assistant", page_icon="📊", layout="wide")

EXAMPLES = [q.strip() for q in (ROOT / "examples" / "example_questions.txt").read_text().splitlines() if q.strip()]
REPORT = ROOT / "eval" / "results" / "latest.json"


@st.cache_resource
def get_engine() -> Engine:
    return Engine()


settings = get_settings()
engine = get_engine()

# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Pipeline")
    st.text_input("Gemini model", value=settings.gemini_model, disabled=True,
                  help="Set with GEMINI_MODEL in .env.")
    st.caption("Accuracy techniques (turn off to compare):")
    descriptions = st.toggle("Data dictionary in prompt", value=True)
    values = st.toggle("Value grounding (allowed values, date ranges)", value=True)
    few_shot = st.slider("Matched few-shot examples", 0, 6, 4)
    self_correct = st.toggle("Self-correction loop", value=True)
    table_selection = st.toggle("Relevant-table selection", value=True,
                                help="Send only the tables relevant to the question (keyword + embedding score, "
                                     "then foreign-key closure) instead of the full schema.")
    st.divider()
    simulate_fault = st.toggle("Demo: inject a faulty first attempt", value=False,
                               help="Renames one column in the first generated query so you can watch the "
                                    "self-correction loop recover. For demonstrations only.")
    if not engine.llm.available:
        st.error("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")

options = PipelineOptions(descriptions=descriptions, values=values, few_shot=few_shot,
                          self_correct=self_correct, table_selection=table_selection)

st.title("📊 Text-to-SQL Finance Assistant")
st.caption("Ask a question about the (synthetic) company finances. You get the SQL, the result table and a chart. "
           "Read-only: only SELECT queries can run.")

tab_ask, tab_acc, tab_schema = st.tabs(["Ask", "Accuracy", "Data dictionary"])

# ---------------------------------------------------------------------- ask
with tab_ask:
    st.write("**Try an example** (fills the box below; press Ask to run):")
    cols = st.columns(2)
    for i, ex in enumerate(EXAMPLES):
        if cols[i % 2].button(ex, key=f"ex{i}", use_container_width=True):
            st.session_state.question = ex
            st.session_state.result = None   # clear the previous answer until the user asks

    with st.form("ask"):
        question = st.text_input("Your question", key="question",
                                 placeholder="e.g. Which customers paid late most often in 2026?")
        submitted = st.form_submit_button("Ask", type="primary")
    if submitted:
        st.session_state.run = True

    if st.session_state.get("run") and st.session_state.get("question", "").strip():
        st.session_state.run = False
        with st.spinner("Generating SQL..."):
            try:
                st.session_state.result = engine.run(st.session_state.question.strip(), options,
                                                     simulate_fault=simulate_fault)
            except Exception as e:  # noqa: BLE001
                st.session_state.result = None
                st.error(f"{type(e).__name__}: {e}")

    result = st.session_state.get("result")
    if result is not None:
        n_in, n_out = result.tokens
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Rows", len(result.rows))
        m2.metric("Attempts", len(result.attempts))
        m3.metric("Latency", f"{result.latency_s:.1f}s")
        m4.metric("Tokens", f"{(n_in + n_out) / 1000:.1f}k", help=f"{n_in:,} in / {n_out:,} out (incl. thinking)")

        with st.expander("Generated SQL", expanded=True):
            st.code(result.sql or "", language="sql")

        if len(result.attempts) > 1 or result.error:
            with st.expander(f"Self-correction trace ({len(result.attempts)} attempts)", expanded=True):
                for i, a in enumerate(result.attempts, 1):
                    label = {"initial": "Initial query", "error": "Retry after error",
                             "empty_result": "Review after empty result"}[a.reason]
                    if a.simulated_fault:
                        label += " (fault injected for demo)"
                    status = f"❌ {a.error}" if a.error else f"✅ {a.rows} rows"
                    st.markdown(f"**{i}. {label}** · {a.latency_s:.1f}s · {status}")
                    st.code(a.sql, language="sql")

        if result.selection:
            sel = result.selection
            with st.expander(f"Tables sent to the model: {', '.join(sel.tables)}"):
                st.caption(("Keyword + embedding" if sel.used_embeddings else "Keyword only (embeddings unavailable)")
                           + f" scoring. Added for joins/lookups: {', '.join(sel.added_by_fk) or 'none'}.")
                st.dataframe(pd.DataFrame(sel.scores).T.sort_values("combined", ascending=False),
                             use_container_width=True)

        if result.error:
            st.error(f"Could not answer after {len(result.attempts)} attempts. Last error: {result.error}")
        else:
            df = result.df
            st.dataframe(df, use_container_width=True, hide_index=True,
                         column_config={c: st.column_config.NumberColumn(format=f)
                                        for c, f in charts.number_formats(df).items()})
            spec = charts.choose_chart(df, result.question)
            fig = charts.render(df, spec)
            if fig is not None:
                st.plotly_chart(fig, use_container_width=True)
                st.caption(f"{spec.kind.title()} chart: {spec.reason}")
            st.download_button("Download CSV", df.to_csv(index=False), "result.csv", "text/csv")

# ----------------------------------------------------------------- accuracy
with tab_acc:
    if not REPORT.exists():
        st.info("No eval report yet. Run `python -m eval.run_eval` to generate one.")
    else:
        rep = json.loads(REPORT.read_text())
        st.subheader("Execution accuracy")
        st.caption(f"{rep['n_questions']} questions × {rep['runs']} run(s) · model `{rep['model']}` · "
                   f"generated {rep['generated_at']}. A question passes when the generated query returns the "
                   "same result as the hand-written gold query (row order ignored unless the question asks "
                   "for an order; extra columns allowed; numbers within 0.01 or 0.1%).")
        cfgs = rep["configs"]
        final = cfgs[-1]
        c1, c2, c3 = st.columns(3)
        c1.metric("Baseline", f"{cfgs[0]['accuracy']:.0%}")
        c2.metric("Full pipeline", f"{final['accuracy']:.0%}", f"{(final['accuracy'] - cfgs[0]['accuracy']) * 100:+.0f} pts")
        c3.metric("Avg latency (full)", f"{final['avg_latency_s']:.1f}s")

        st.markdown("**Each technique added in turn**")
        abl = pd.DataFrame([{
            "Configuration": c["name"], "Accuracy": c["accuracy"], "± (runs)": c.get("accuracy_std", 0),
            "Avg attempts": c["avg_attempts"], "Avg latency (s)": c["avg_latency_s"],
            "Avg tokens in": c["avg_tokens_in"],
        } for c in cfgs])
        st.dataframe(abl.style.format({"Accuracy": "{:.0%}", "± (runs)": "{:.1%}", "Avg attempts": "{:.2f}",
                                       "Avg latency (s)": "{:.1f}", "Avg tokens in": "{:,.0f}"}),
                     use_container_width=True, hide_index=True)

        by_cat = pd.DataFrame([{"Configuration": c["name"], "Category": k, "Accuracy": v}
                               for c in cfgs for k, v in c["by_category"].items()])
        fig = px.bar(by_cat, x="Category", y="Accuracy", color="Configuration", barmode="group",
                     category_orders={"Configuration": [c["name"] for c in cfgs]})
        fig.update_layout(yaxis_tickformat=".0%", height=400, margin=dict(l=10, r=10, t=30, b=10))
        st.markdown("**Accuracy by question type**")
        st.plotly_chart(fig, use_container_width=True)

        fails = [r for r in rep["results"] if r["config"] == final["name"] and not r["passed"]]
        st.markdown(f"**Failures in the full pipeline ({len(fails)})**")
        for r in fails:
            with st.expander(f"{r['id']} · {r['category']} · {r['question']}"):
                st.write(r["reason"])
                st.code(r["sql"] or "", language="sql")

# ------------------------------------------------------------------- schema
with tab_schema:
    st.caption("This is what grounds the model: table and column descriptions plus allowed values read from the data.")
    st.code(engine.catalog.render(), language="text")
