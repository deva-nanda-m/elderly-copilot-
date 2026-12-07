"""
Weekly Sentiment Analysis PDF Report Generator & Scheduler.

Reuses existing `sentiment_records` in `eldercare_sentiment.db` (`backend/sentiment/database.py`)
to compile non-clinical, language-based weekly wellbeing reports with charts and tables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import textwrap
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages

from .database import (
    DEFAULT_DB_PATH,
    get_records_for_elder_all,
    get_weekly_report_by_period,
    save_weekly_report_metadata,
)
from .models import MEDICAL_DISCLAIMER

logger = logging.getLogger("weekly_sentiment_reports")

REPORT_TIMEZONE_NAME = "Asia/Kolkata"
REPORT_TZ = timezone(timedelta(hours=5, minutes=30))
DEFAULT_REPORTS_DIR = Path(__file__).resolve().parent.parent / "reports" / "weekly_sentiment"

SENTIMENT_KEYS = ("positive", "neutral", "negative", "mixed")
EMOTION_KEYS = ("happy", "calm", "sad", "lonely", "anxious", "frustrated")
MIN_WEEKLY_MESSAGES_SUFFICIENT = 3


def parse_record_timestamp_local(ts_str: str) -> Optional[datetime]:
    """Parses ISO-8601 timestamp string and converts to Asia/Kolkata."""
    if not ts_str or not ts_str.strip():
        return None
    cleaned = ts_str.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(REPORT_TZ)


def get_completed_week_bounds(now_dt: Optional[datetime] = None) -> Tuple[date, date]:
    """
    Returns (week_start, week_end) for the most recently completed Monday-Sunday
    calendar week in Asia/Kolkata.
    """
    now_local = (now_dt or datetime.now(timezone.utc)).astimezone(REPORT_TZ)
    current_monday = now_local.date() - timedelta(days=now_local.date().weekday())
    prev_monday = current_monday - timedelta(days=7)
    prev_sunday = prev_monday + timedelta(days=6)
    return prev_monday, prev_sunday


def get_week_bounds_for_date(target_date: date) -> Tuple[date, date]:
    """Returns the Monday-Sunday bounds containing `target_date`."""
    monday = target_date - timedelta(days=target_date.weekday())
    return monday, monday + timedelta(days=6)


def _filter_records_by_week(
    all_records: List[Dict[str, Any]],
    week_start: date,
    week_end: date,
) -> List[Dict[str, Any]]:
    matched: List[Dict[str, Any]] = []
    for r in all_records:
        local_dt = parse_record_timestamp_local(str(r.get("timestamp", "")))
        if local_dt is None:
            continue
        rec_date = local_dt.date()
        if week_start <= rec_date <= week_end:
            item = dict(r)
            item["_local_date"] = rec_date.isoformat()
            matched.append(item)
    return matched


def _summarize_period(
    records: List[Dict[str, Any]],
    week_start: date,
    week_end: date,
) -> Dict[str, Any]:
    total_messages = len(records)
    sessions = {r.get("session_id") for r in records if r.get("session_id")}
    total_sessions = len(sessions)

    sent_counts = Counter()
    emot_counts = Counter()
    confidences: List[float] = []
    by_day: Dict[str, List[Dict[str, Any]]] = {}

    for i in range(7):
        d_str = (week_start + timedelta(days=i)).isoformat()
        by_day[d_str] = []

    for r in records:
        s = str(r.get("sentiment") or "neutral").lower()
        e = str(r.get("emotion") or "calm").lower()
        sent_counts[s] += 1
        emot_counts[e] += 1
        try:
            confidences.append(float(r.get("confidence", 0.0)))
        except (TypeError, ValueError):
            pass
        d_str = r.get("_local_date")
        if d_str in by_day:
            by_day[d_str].append(r)

    sentiment_pct = {
        k: round((sent_counts.get(k, 0) / total_messages) * 100.0, 1) if total_messages > 0 else 0.0
        for k in SENTIMENT_KEYS
    }
    emotion_pct = {
        k: round((emot_counts.get(k, 0) / total_messages) * 100.0, 1) if total_messages > 0 else 0.0
        for k in EMOTION_KEYS
    }

    daily_trends: List[Dict[str, Any]] = []
    active_days = 0
    for d_str in sorted(by_day.keys()):
        d_rows = by_day[d_str]
        cnt = len(d_rows)
        if cnt > 0:
            active_days += 1
        d_sent = Counter(str(x.get("sentiment") or "neutral").lower() for x in d_rows)
        d_emot = Counter(str(x.get("emotion") or "calm").lower() for x in d_rows)
        daily_trends.append({
            "date": d_str,
            "weekday": datetime.strptime(d_str, "%Y-%m-%d").strftime("%a"),
            "total_messages": cnt,
            "positive": d_sent.get("positive", 0),
            "neutral": d_sent.get("neutral", 0),
            "negative": d_sent.get("negative", 0),
            "mixed": d_sent.get("mixed", 0),
            "dominant_sentiment": d_sent.most_common(1)[0][0] if d_sent else None,
            "dominant_emotion": d_emot.most_common(1)[0][0] if d_emot else None,
        })

    frequent_emotions = [
        {
            "emotion": emo,
            "count": count,
            "percentage": round((count / total_messages) * 100.0, 1) if total_messages > 0 else 0.0,
        }
        for emo, count in emot_counts.most_common()
    ]

    avg_conf = round(sum(confidences) / len(confidences), 3) if confidences else None
    min_conf = round(min(confidences), 3) if confidences else None
    max_conf = round(max(confidences), 3) if confidences else None
    low_conf_count = sum(1 for c in confidences if c < 0.6)

    insufficient_data = total_messages < MIN_WEEKLY_MESSAGES_SUFFICIENT
    dominant_sentiment = sent_counts.most_common(1)[0][0] if sent_counts else None
    dominant_emotion = emot_counts.most_common(1)[0][0] if emot_counts else None

    return {
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "total_messages": total_messages,
        "total_sessions": total_sessions,
        "active_days": active_days,
        "insufficient_data": insufficient_data,
        "sentiment_counts": {k: sent_counts.get(k, 0) for k in SENTIMENT_KEYS},
        "sentiment_percentages": sentiment_pct,
        "emotion_counts": {k: emot_counts.get(k, 0) for k in EMOTION_KEYS},
        "emotion_percentages": emotion_pct,
        "frequent_emotions": frequent_emotions,
        "dominant_sentiment": dominant_sentiment,
        "dominant_emotion": dominant_emotion,
        "average_confidence": avg_conf,
        "min_confidence": min_conf,
        "max_confidence": max_conf,
        "low_confidence_count": low_conf_count,
        "daily_trends": daily_trends,
    }


def compute_weekly_sentiment_analytics(
    *,
    elder_id: str,
    elder_name: Optional[str] = None,
    week_start: date,
    week_end: date,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Aggregates current week + previous week metrics from `sentiment_records`.
    """
    all_records = get_records_for_elder_all(elder_id, db_path=db_path)
    curr_records = _filter_records_by_week(all_records, week_start, week_end)

    prev_start = week_start - timedelta(days=7)
    prev_end = week_end - timedelta(days=7)
    prev_records = _filter_records_by_week(all_records, prev_start, prev_end)

    curr = _summarize_period(curr_records, week_start, week_end)
    prev = _summarize_period(prev_records, prev_start, prev_end)

    # Previous-week comparison
    if curr["insufficient_data"] or prev["insufficient_data"]:
        comparison: Dict[str, Any] = {
            "comparable": False,
            "previous_week_start": prev_start.isoformat(),
            "previous_week_end": prev_end.isoformat(),
            "previous_total_messages": prev["total_messages"],
            "reason": (
                "Insufficient data in the current week and/or previous week "
                f"(minimum {MIN_WEEKLY_MESSAGES_SUFFICIENT} analysed messages per week required)."
            ),
        }
    else:
        pos_delta = round(curr["sentiment_percentages"]["positive"] - prev["sentiment_percentages"]["positive"], 1)
        neg_delta = round(curr["sentiment_percentages"]["negative"] - prev["sentiment_percentages"]["negative"], 1)
        neu_delta = round(curr["sentiment_percentages"]["neutral"] - prev["sentiment_percentages"]["neutral"], 1)
        msg_delta = curr["total_messages"] - prev["total_messages"]
        sess_delta = curr["total_sessions"] - prev["total_sessions"]
        comparison = {
            "comparable": True,
            "previous_week_start": prev_start.isoformat(),
            "previous_week_end": prev_end.isoformat(),
            "previous_total_messages": prev["total_messages"],
            "previous_total_sessions": prev["total_sessions"],
            "previous_positive_pct": prev["sentiment_percentages"]["positive"],
            "previous_negative_pct": prev["sentiment_percentages"]["negative"],
            "previous_neutral_pct": prev["sentiment_percentages"]["neutral"],
            "previous_dominant_emotion": prev["dominant_emotion"],
            "message_count_delta": msg_delta,
            "session_count_delta": sess_delta,
            "positive_pct_delta": pos_delta,
            "negative_pct_delta": neg_delta,
            "neutral_pct_delta": neu_delta,
        }

    # Caregiver follow-up observations (non-diagnostic)
    observations: List[str] = []
    if curr["total_messages"] == 0:
        observations.append(
            "No analysed conversational utterances were recorded during this week. "
            "Encourage regular voice or text check-ins on the ElderCare app."
        )
    elif curr["insufficient_data"]:
        observations.append(
            f"Only {curr['total_messages']} message(s) were recorded across {curr['active_days']} day(s). "
            "More conversational turns are needed for reliable weekly emotional trends."
        )
    else:
        lonely_cnt = curr["emotion_counts"].get("lonely", 0)
        sad_cnt = curr["emotion_counts"].get("sad", 0)
        anxious_cnt = curr["emotion_counts"].get("anxious", 0)
        frust_cnt = curr["emotion_counts"].get("frustrated", 0)

        if lonely_cnt >= 2:
            observations.append(
                f"Loneliness language cues appeared {lonely_cnt} time(s). Scheduling regular family calls or visits may help."
            )
        if anxious_cnt >= 2:
            observations.append(
                f"Anxious language cues appeared {anxious_cnt} time(s). Gently check on daily comfort, routines, and medication questions."
            )
        if sad_cnt >= 2:
            observations.append(
                f"Sadness language cues appeared {sad_cnt} time(s). Supportive companionship and follow-up check-ins are recommended."
            )
        if frust_cnt >= 2:
            observations.append(
                f"Frustration cues appeared {frust_cnt} time(s). Review whether daily tasks or reminders feel stressful."
            )
        if comparison.get("comparable"):
            if comparison["negative_pct_delta"] >= 15.0:
                observations.append(
                    f"Estimated negative-sentiment share increased by {comparison['negative_pct_delta']:+.1f} percentage points compared with the previous week."
                )
            elif comparison["positive_pct_delta"] >= 15.0:
                observations.append(
                    f"Estimated positive-sentiment share improved by {comparison['positive_pct_delta']:+.1f} percentage points compared with the previous week."
                )
        if not observations:
            observations.append(
                f"Conversational tone remained generally steady this week (most frequent estimated emotion: {curr['dominant_emotion']})."
            )

    # Limitations & warnings
    limitations: List[str] = [
        "All metrics are automated, language-based sentiment estimates from text transcripts — NOT a medical, psychological, or psychiatric diagnosis.",
    ]
    if curr["insufficient_data"]:
        limitations.append(
            f"Insufficient data warning: {curr['total_messages']} message(s) found (minimum {MIN_WEEKLY_MESSAGES_SUFFICIENT} recommended for stable distribution estimates)."
        )
    elif curr["active_days"] < 3:
        limitations.append(
            f"Sparse coverage warning: activity occurred on only {curr['active_days']} of 7 days this week."
        )
    if curr["low_confidence_count"] > 0:
        limitations.append(
            f"{curr['low_confidence_count']} of {curr['total_messages']} message(s) had classifier confidence below 0.60."
        )

    return {
        "elder_id": elder_id,
        "elder_name": elder_name or elder_id,
        "timezone": REPORT_TIMEZONE_NAME,
        "current_week": curr,
        "previous_week_comparison": comparison,
        "caregiver_observations": observations,
        "limitations": limitations,
        "disclaimer": MEDICAL_DISCLAIMER,
    }


def render_weekly_sentiment_pdf(analytics: Dict[str, Any], output_pdf_path: Path) -> Path:
    """Renders a structured 2-page PDF report with charts and tables."""
    output_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    curr = analytics["current_week"]
    comp = analytics["previous_week_comparison"]

    with PdfPages(str(output_pdf_path)) as pdf:
        # ------------------------------------------------------------------
        # PAGE 1: OVERVIEW, KPI SUMMARY, SENTIMENT & EMOTION CHARTS
        # ------------------------------------------------------------------
        fig = plt.figure(figsize=(8.27, 11.69))  # A4 portrait
        fig.patch.set_facecolor("white")

        # Header Banner
        header_ax = fig.add_axes([0.05, 0.89, 0.90, 0.085])
        header_ax.axis("off")
        header_ax.add_patch(plt.Rectangle((0, 0), 1, 1, color="#0A6C7E", transform=header_ax.transAxes))
        header_ax.text(
            0.025, 0.64,
            "ElderCare Copilot — Weekly Sentiment Analysis Report",
            color="white", fontsize=15, fontweight="bold", va="center",
        )
        header_ax.text(
            0.025, 0.25,
            f"Elder: {analytics['elder_name']} ({analytics['elder_id']})  |  "
            f"Period: {curr['week_start']} to {curr['week_end']} ({analytics['timezone']})",
            color="#D9F0F2", fontsize=9.5, va="center",
        )

        # KPI Summary Table
        kpi_ax = fig.add_axes([0.05, 0.77, 0.90, 0.10])
        kpi_ax.axis("off")
        kpi_ax.text(0.0, 0.92, "1. Weekly Overview (Language-Based Estimates)", fontsize=11, fontweight="bold", color="#05495A")
        avg_conf_str = f"{curr['average_confidence']:.2f}" if curr["average_confidence"] is not None else "Unavailable"
        dom_sent_str = (curr["dominant_sentiment"] or "Unavailable").upper()
        dom_emot_str = (curr["dominant_emotion"] or "Unavailable").upper()
        kpi_rows = [
            ["Analysed Messages", "Conversation Sessions", "Active Days", "Avg Confidence", "Dominant Sentiment", "Top Emotion"],
            [str(curr["total_messages"]), str(curr["total_sessions"]), f"{curr['active_days']} / 7", avg_conf_str, dom_sent_str, dom_emot_str],
        ]
        kpi_table = kpi_ax.table(cellText=kpi_rows, loc="center", cellLoc="center", bbox=[0.0, 0.05, 1.0, 0.75])
        kpi_table.auto_set_font_size(False)
        kpi_table.set_fontsize(8.5)
        for (r, c), cell in kpi_table.get_celld().items():
            cell.set_edgecolor("#D9E3EA")
            if r == 0:
                cell.set_facecolor("#EAF4F6")
                cell.set_text_props(weight="bold", color="#05495A")
            else:
                cell.set_facecolor("#FFFFFF")
                cell.set_text_props(weight="bold", color="#14232E")

        # Insufficient data / notice banner if applicable
        if curr["insufficient_data"]:
            warn_ax = fig.add_axes([0.05, 0.705, 0.90, 0.05])
            warn_ax.axis("off")
            warn_ax.add_patch(plt.Rectangle((0, 0), 1, 1, facecolor="#FFF4E5", edgecolor="#F59E0B", linewidth=1.2))
            warn_ax.text(
                0.02, 0.5,
                f"Insufficient Data Notice: Only {curr['total_messages']} analysed message(s) recorded this week "
                f"(minimum {MIN_WEEKLY_MESSAGES_SUFFICIENT} recommended for reliable distribution summaries).",
                fontsize=8.5, color="#92400E", va="center", fontweight="bold",
            )

        # Chart 1: Sentiment Distribution
        sent_ax = fig.add_axes([0.07, 0.42, 0.39, 0.24])
        sent_labels = ["Positive", "Neutral", "Negative", "Mixed"]
        sent_vals = [curr["sentiment_percentages"][k] for k in SENTIMENT_KEYS]
        sent_cnts = [curr["sentiment_counts"][k] for k in SENTIMENT_KEYS]
        sent_colors = ["#12A383", "#64748B", "#DC2626", "#D97706"]
        bars1 = sent_ax.bar(sent_labels, sent_vals, color=sent_colors, width=0.55)
        sent_ax.set_ylim(0, 108)
        sent_ax.set_ylabel("Share (%)", fontsize=8.5)
        sent_ax.set_title("2. Sentiment Distribution", fontsize=10.5, fontweight="bold", color="#05495A", pad=8)
        sent_ax.tick_params(axis="both", labelsize=8)
        sent_ax.grid(axis="y", linestyle="--", alpha=0.35)
        for bar, pct, cnt in zip(bars1, sent_vals, sent_cnts):
            sent_ax.text(
                bar.get_x() + bar.get_width() / 2.0,
                bar.get_height() + 2,
                f"{pct:.1f}%\n({cnt})",
                ha="center", va="bottom", fontsize=7.5, color="#14232E",
            )

        # Chart 2: Emotion Distribution
        emot_ax = fig.add_axes([0.56, 0.42, 0.39, 0.24])
        emot_labels = [k.capitalize() for k in EMOTION_KEYS]
        emot_cnts = [curr["emotion_counts"][k] for k in EMOTION_KEYS]
        emot_colors = ["#12A383", "#0A6C7E", "#475569", "#7C3AED", "#D97706", "#DC2626"]
        y_pos = list(range(len(emot_labels)))
        bars2 = emot_ax.barh(y_pos, emot_cnts, color=emot_colors, height=0.58)
        emot_ax.set_yticks(y_pos)
        emot_ax.set_yticklabels(emot_labels, fontsize=8)
        emot_ax.invert_yaxis()
        max_ec = max(emot_cnts) if emot_cnts else 1
        emot_ax.set_xlim(0, max(3, max_ec + max(1, int(max_ec * 0.25))))
        emot_ax.set_xlabel("Message Count", fontsize=8.5)
        emot_ax.set_title("3. Emotion Distribution", fontsize=10.5, fontweight="bold", color="#05495A", pad=8)
        emot_ax.tick_params(axis="x", labelsize=8)
        emot_ax.grid(axis="x", linestyle="--", alpha=0.35)
        for bar, cnt in zip(bars2, emot_cnts):
            pct = curr["emotion_percentages"][EMOTION_KEYS[bars2.index(bar)]]
            emot_ax.text(
                bar.get_width() + 0.1,
                bar.get_y() + bar.get_height() / 2.0,
                f"{cnt} ({pct:.0f}%)",
                va="center", fontsize=7.5, color="#14232E",
            )

        # Frequent Emotions & Sentiment Breakdown Table
        freq_ax = fig.add_axes([0.05, 0.16, 0.90, 0.20])
        freq_ax.axis("off")
        freq_ax.text(0.0, 0.93, "4. Frequently Detected Emotions & Sentiment Counts", fontsize=10.5, fontweight="bold", color="#05495A")
        freq_rows = [["Rank", "Emotion", "Count", "Share (%)", "Sentiment Category", "Count", "Share (%)"]]
        for idx in range(max(4, len(SENTIMENT_KEYS))):
            if idx < len(curr["frequent_emotions"]):
                fe = curr["frequent_emotions"][idx]
                e_rank, e_name, e_cnt, e_pct = str(idx + 1), fe["emotion"].capitalize(), str(fe["count"]), f"{fe['percentage']:.1f}%"
            else:
                e_rank, e_name, e_cnt, e_pct = "-", "-", "-", "-"
            if idx < len(SENTIMENT_KEYS):
                sk = SENTIMENT_KEYS[idx]
                s_name, s_cnt, s_pct = sk.capitalize(), str(curr["sentiment_counts"][sk]), f"{curr['sentiment_percentages'][sk]:.1f}%"
            else:
                s_name, s_cnt, s_pct = "-", "-", "-"
            freq_rows.append([e_rank, e_name, e_cnt, e_pct, s_name, s_cnt, s_pct])

        freq_table = freq_ax.table(cellText=freq_rows, loc="center", cellLoc="center", bbox=[0.0, 0.0, 1.0, 0.84])
        freq_table.auto_set_font_size(False)
        freq_table.set_fontsize(8)
        for (r, c), cell in freq_table.get_celld().items():
            cell.set_edgecolor("#D9E3EA")
            if r == 0:
                cell.set_facecolor("#EAF4F6")
                cell.set_text_props(weight="bold", color="#05495A")
            else:
                cell.set_facecolor("#FFFFFF" if r % 2 == 1 else "#F8FAFC")

        # Non-Diagnostic Disclaimer Footer
        disc_ax = fig.add_axes([0.05, 0.04, 0.90, 0.085])
        disc_ax.axis("off")
        disc_ax.add_patch(plt.Rectangle((0, 0), 1, 1, facecolor="#F1F5F9", edgecolor="#CBD5E1"))
        wrapped_disc = "\n".join(textwrap.wrap(
            "NON-DIAGNOSTIC NOTICE: These results are automated language-based sentiment estimates from conversational "
            "transcripts for wellbeing awareness only. They are NOT a medical, psychological, or psychiatric diagnosis.",
            width=105,
        ))
        disc_ax.text(0.02, 0.5, wrapped_disc, fontsize=8, color="#334155", va="center")

        pdf.savefig(fig)
        plt.close(fig)

        # ------------------------------------------------------------------
        # PAGE 2: DAILY TRENDS, PREVIOUS-WEEK COMPARISON, OBSERVATIONS
        # ------------------------------------------------------------------
        fig2 = plt.figure(figsize=(8.27, 11.69))
        fig2.patch.set_facecolor("white")

        # Page 2 Header
        p2_head = fig2.add_axes([0.05, 0.92, 0.90, 0.04])
        p2_head.axis("off")
        p2_head.text(
            0.0, 0.5,
            f"Weekly Trends, Comparison & Caregiver Follow-Up  |  {analytics['elder_name']} ({curr['week_start']} to {curr['week_end']})",
            fontsize=10.5, fontweight="bold", color="#05495A", va="center",
        )
        p2_head.plot([0, 1], [0.05, 0.05], color="#D9E3EA", linewidth=1, transform=p2_head.transAxes)

        # Chart 3: Daily Sentiment Trend (Stacked Bar)
        trend_ax = fig2.add_axes([0.08, 0.68, 0.86, 0.20])
        days_lbl = [f"{d['weekday']}\n{d['date'][5:]}" for d in curr["daily_trends"]]
        pos_arr = [d["positive"] for d in curr["daily_trends"]]
        neu_arr = [d["neutral"] for d in curr["daily_trends"]]
        neg_arr = [d["negative"] for d in curr["daily_trends"]]
        mix_arr = [d["mixed"] for d in curr["daily_trends"]]
        x = list(range(len(days_lbl)))

        trend_ax.bar(x, pos_arr, label="Positive", color="#12A383", width=0.55)
        b_neu = pos_arr
        trend_ax.bar(x, neu_arr, bottom=b_neu, label="Neutral", color="#64748B", width=0.55)
        b_neg = [a + b for a, b in zip(b_neu, neu_arr)]
        trend_ax.bar(x, neg_arr, bottom=b_neg, label="Negative", color="#DC2626", width=0.55)
        b_mix = [a + b for a, b in zip(b_neg, neg_arr)]
        trend_ax.bar(x, mix_arr, bottom=b_mix, label="Mixed", color="#D97706", width=0.55)

        trend_ax.set_xticks(x)
        trend_ax.set_xticklabels(days_lbl, fontsize=8)
        trend_ax.set_ylabel("Messages", fontsize=8.5)
        trend_ax.set_title("5. Daily Sentiment Trend (Mon–Sun)", fontsize=10.5, fontweight="bold", color="#05495A", pad=6)
        trend_ax.legend(loc="upper right", ncol=4, fontsize=7.5, frameon=True)
        trend_ax.grid(axis="y", linestyle="--", alpha=0.35)

        # Daily Breakdown Table
        dt_ax = fig2.add_axes([0.05, 0.43, 0.90, 0.21])
        dt_ax.axis("off")
        dt_ax.text(0.0, 0.94, "6. Daily Breakdown Table", fontsize=10, fontweight="bold", color="#05495A")
        dt_rows = [["Date", "Day", "Messages", "Pos / Neu / Neg / Mix", "Dominant Sentiment", "Dominant Emotion"]]
        for d in curr["daily_trends"]:
            breakdown = f"{d['positive']} / {d['neutral']} / {d['negative']} / {d['mixed']}"
            dt_rows.append([
                d["date"],
                d["weekday"],
                str(d["total_messages"]),
                breakdown,
                (d["dominant_sentiment"] or "No data").capitalize(),
                (d["dominant_emotion"] or "No data").capitalize(),
            ])
        dt_table = dt_ax.table(cellText=dt_rows, loc="center", cellLoc="center", bbox=[0.0, 0.0, 1.0, 0.87])
        dt_table.auto_set_font_size(False)
        dt_table.set_fontsize(7.8)
        for (r, c), cell in dt_table.get_celld().items():
            cell.set_edgecolor("#D9E3EA")
            if r == 0:
                cell.set_facecolor("#EAF4F6")
                cell.set_text_props(weight="bold", color="#05495A")
            else:
                cell.set_facecolor("#FFFFFF" if r % 2 == 1 else "#F8FAFC")

        # Previous-Week Comparison Section
        cmp_ax = fig2.add_axes([0.05, 0.26, 0.90, 0.14])
        cmp_ax.axis("off")
        cmp_ax.text(0.0, 0.90, "7. Comparison With Previous Week", fontsize=10, fontweight="bold", color="#05495A")
        if comp.get("comparable"):
            cmp_rows = [
                ["Metric", f"Previous ({comp['previous_week_start']} to {comp['previous_week_end']})", f"Current ({curr['week_start']} to {curr['week_end']})", "Change"],
                ["Analysed Messages", str(comp["previous_total_messages"]), str(curr["total_messages"]), f"{comp['message_count_delta']:+d}"],
                ["Conversation Sessions", str(comp["previous_total_sessions"]), str(curr["total_sessions"]), f"{comp['session_count_delta']:+d}"],
                ["Positive Share", f"{comp['previous_positive_pct']:.1f}%", f"{curr['sentiment_percentages']['positive']:.1f}%", f"{comp['positive_pct_delta']:+.1f} pp"],
                ["Negative Share", f"{comp['previous_negative_pct']:.1f}%", f"{curr['sentiment_percentages']['negative']:.1f}%", f"{comp['negative_pct_delta']:+.1f} pp"],
            ]
            cmp_table = cmp_ax.table(cellText=cmp_rows, loc="center", cellLoc="center", bbox=[0.0, 0.0, 1.0, 0.80])
            cmp_table.auto_set_font_size(False)
            cmp_table.set_fontsize(7.8)
            for (r, c), cell in cmp_table.get_celld().items():
                cell.set_edgecolor("#D9E3EA")
                if r == 0:
                    cell.set_facecolor("#EAF4F6")
                    cell.set_text_props(weight="bold", color="#05495A")
                else:
                    cell.set_facecolor("#FFFFFF" if r % 2 == 1 else "#F8FAFC")
        else:
            cmp_ax.add_patch(plt.Rectangle((0, 0.1), 1, 0.65, facecolor="#F8FAFC", edgecolor="#CBD5E1"))
            cmp_ax.text(0.02, 0.42, comp.get("reason", "Insufficient previous-week data for comparison."), fontsize=8.5, color="#475569", va="center")

        # Caregiver Observations & Confidence / Limitations
        obs_ax = fig2.add_axes([0.05, 0.05, 0.90, 0.19])
        obs_ax.axis("off")
        obs_ax.text(0.0, 0.93, "8. Caregiver Follow-Up Observations & 9. Confidence / Data Limitations", fontsize=10, fontweight="bold", color="#05495A")

        lines: List[str] = ["Caregiver Observations:"]
        for ob in analytics["caregiver_observations"]:
            lines.extend(textwrap.wrap(f"• {ob}", width=108))
        lines.append("")
        conf_range = (
            f"avg {curr['average_confidence']:.2f}, min {curr['min_confidence']:.2f}, max {curr['max_confidence']:.2f}"
            if curr["average_confidence"] is not None
            else "unavailable (no records)"
        )
        lines.append(f"Confidence Summary: {conf_range}")
        lines.append("Data Limitations & Warnings:")
        for lim in analytics["limitations"]:
            lines.extend(textwrap.wrap(f"• {lim}", width=108))

        obs_ax.text(0.01, 0.83, "\n".join(lines), fontsize=7.8, color="#1E293B", va="top", linespacing=1.3)

        pdf.savefig(fig2)
        plt.close(fig2)

    return output_pdf_path


def generate_weekly_sentiment_report(
    *,
    elder_id: str,
    elder_name: Optional[str] = None,
    week_start: Optional[date] = None,
    week_end: Optional[date] = None,
    db_path: Optional[Path] = None,
    reports_dir: Optional[Path] = None,
) -> Tuple[Dict[str, Any], bool]:
    """
    Idempotently generates and persists a weekly sentiment PDF report for (elder_id, week_start, week_end).
    Returns (report_metadata_dict, already_existed).
    """
    if week_start is None or week_end is None:
        week_start, week_end = get_completed_week_bounds()

    ws_str = week_start.isoformat()
    we_str = week_end.isoformat()

    existing = get_weekly_report_by_period(elder_id, ws_str, we_str, db_path=db_path)
    if existing and Path(existing["file_path"]).exists():
        return existing, True

    analytics = compute_weekly_sentiment_analytics(
        elder_id=elder_id,
        elder_name=elder_name,
        week_start=week_start,
        week_end=week_end,
        db_path=db_path,
    )
    curr = analytics["current_week"]

    base_dir = Path(reports_dir) if reports_dir else DEFAULT_REPORTS_DIR
    safe_elder = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in elder_id)
    out_path = base_dir / safe_elder / f"weekly_sentiment_{ws_str}_to_{we_str}.pdf"
    render_weekly_sentiment_pdf(analytics, out_path)

    report_id = existing["id"] if existing else f"wsr_{safe_elder}_{ws_str}_{secrets.token_hex(3)}"
    now_iso = datetime.now(timezone.utc).isoformat()
    saved, already_existed = save_weekly_report_metadata(
        report_id=report_id,
        elder_id=elder_id,
        week_start=ws_str,
        week_end=we_str,
        timezone_name=REPORT_TIMEZONE_NAME,
        generated_at=now_iso,
        file_path=str(out_path.resolve()),
        total_messages=curr["total_messages"],
        total_sessions=curr["total_sessions"],
        insufficient_data=curr["insufficient_data"],
        average_confidence=curr["average_confidence"],
        dominant_sentiment=curr["dominant_sentiment"],
        dominant_emotion=curr["dominant_emotion"],
        summary_json=json.dumps({
            "sentiment_percentages": curr["sentiment_percentages"],
            "emotion_counts": curr["emotion_counts"],
            "previous_week_comparison": analytics["previous_week_comparison"],
            "caregiver_observations": analytics["caregiver_observations"],
        }, ensure_ascii=False),
        db_path=db_path,
    )
    return saved, already_existed


_weekly_report_lock = asyncio.Lock()


async def run_weekly_sentiment_report_cycle(
    *,
    db_provider: Any,
    now_dt: Optional[datetime] = None,
    sentiment_db_path: Optional[Path] = None,
    reports_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """
    Concurrency-safe weekly report check across eligible elders:
    - active elder linked to at least one caregiver (excludes unlinked/test accounts)
    - at least 1 sentiment record during the completed reporting week
    Generates only missing completed-week reports (idempotent across restarts).
    """
    async with _weekly_report_lock:
        week_start, week_end = get_completed_week_bounds(now_dt)
        central_db = db_provider()
        if hasattr(central_db, "list_linked_active_elders"):
            elders = central_db.list_linked_active_elders()
        else:
            elders = central_db.list_active_elders()
        created_reports: List[Dict[str, Any]] = []

        for elder in elders:
            if elder.elder_id.startswith("test_"):
                continue
            try:
                existing = get_weekly_report_by_period(
                    elder.elder_id,
                    week_start.isoformat(),
                    week_end.isoformat(),
                    db_path=sentiment_db_path,
                )
                if existing and Path(existing["file_path"]).exists():
                    continue
                week_records = _filter_records_by_week(
                    get_records_for_elder_all(elder.elder_id, db_path=sentiment_db_path),
                    week_start,
                    week_end,
                )
                if not week_records:
                    continue
                meta, already_existed = await asyncio.to_thread(
                    generate_weekly_sentiment_report,
                    elder_id=elder.elder_id,
                    elder_name=elder.name,
                    week_start=week_start,
                    week_end=week_end,
                    db_path=sentiment_db_path,
                    reports_dir=reports_dir,
                )
                if not already_existed:
                    created_reports.append(meta)
            except Exception as exc:
                logger.warning("Weekly sentiment report error for %s: %s", elder.elder_id, exc)
        return created_reports


async def weekly_report_scheduler_loop(
    stop_event: asyncio.Event,
    db_provider: Any,
    check_interval_seconds: int = 21600,  # every 6 hours
) -> None:
    """Minimal background loop run from FastAPI lifespan."""
    while not stop_event.is_set():
        try:
            await run_weekly_sentiment_report_cycle(db_provider=db_provider)
        except Exception as exc:
            logger.warning("Weekly sentiment scheduler loop error: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=check_interval_seconds)
        except asyncio.TimeoutError:
            continue
