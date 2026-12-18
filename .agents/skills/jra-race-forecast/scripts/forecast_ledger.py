"""予想評価・買い目凍結・事後レビューと候補仮説集計を archive/ 配下で管理するCLI。"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

JST = timezone(timedelta(hours=9))
RACE_CODE_RE = re.compile(r"^\d{16}$")
DEFAULT_ARCHIVE_ROOT = Path("archive")
DEFAULT_FORECASTS_DIR = DEFAULT_ARCHIVE_ROOT / "forecasts"

ERROR_CATEGORIES: tuple[str, ...] = (
    "race_structure_error",
    "pace_error",
    "position_error",
    "horse_ability_error",
    "condition_error",
    "market_error",
    "bet_construction_error",
    "random_event",
)


def _canonical_sha256(payload: dict[str, Any]) -> str:
    """content_sha256 を除いた正規JSONバイト列のSHA-256ハッシュを返す。"""

    body = {k: v for k, v in payload.items() if k != "content_sha256"}
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_race_code(race_code: str) -> tuple[str, str]:
    """16桁race_codeからYYYYMMDDディレクトリ名とISO開催日を検証付きで導出する。"""

    if not RACE_CODE_RE.fullmatch(race_code):
        raise ValueError(f"race_code must be 16 digits: {race_code!r}")
    yyyymmdd = race_code[:8]
    iso_date = f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"
    datetime.strptime(iso_date, "%Y-%m-%d")
    return yyyymmdd, iso_date


def _read_json_input(source: str) -> dict[str, Any]:
    raw_text = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError("input payload must be a JSON object")
    return parsed


def _write_immutable_json(target: Path, payload: dict[str, Any]) -> None:
    """既存ファイルの上書きを禁止してUTF-8 LF JSONを書き出す。"""

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(f"immutable archive file already exists: {target}")
    serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with target.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(serialized)


def ensure_archive(archive_root: Path = DEFAULT_ARCHIVE_ROOT) -> dict[str, Any]:
    """archive/.gitignore と archive/forecasts/ を初期化・検証する。"""

    archive_root.mkdir(parents=True, exist_ok=True)
    forecasts_dir = archive_root / "forecasts"
    forecasts_dir.mkdir(parents=True, exist_ok=True)
    gitignore_path = archive_root / ".gitignore"
    if not gitignore_path.exists():
        gitignore_path.write_text("*\n", encoding="utf-8", newline="\n")
    lines = [line.strip() for line in gitignore_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    gitignore_ok = "*" in lines
    if not gitignore_ok:
        raise ValueError(f"archive/.gitignore must contain '*': {gitignore_path}")
    return {
        "archive_dir": str(archive_root),
        "forecasts_dir": str(forecasts_dir),
        "gitignore_path": str(gitignore_path),
        "gitignore_ok": gitignore_ok,
    }


def _race_dir(forecasts_dir: Path, race_code: str) -> tuple[Path, str]:
    yyyymmdd, iso_date = _validate_race_code(race_code)
    return forecasts_dir / yyyymmdd / race_code, iso_date


def _suffix_for_revision(revision: int | None) -> str:
    if revision is None:
        return ""
    if revision < 1:
        raise ValueError("revision must be >= 1")
    return f"_rev{revision}"


def freeze_evaluation(
    race_code: str,
    payload: dict[str, Any],
    *,
    forecasts_dir: Path = DEFAULT_FORECASTS_DIR,
    revision: int | None = None,
) -> dict[str, Any]:
    """市場比較前の独立評価を凍結保存する。"""

    race_dir, iso_date = _race_dir(forecasts_dir, race_code)
    suffix = _suffix_for_revision(revision)
    target = race_dir / f"01_evaluation{suffix}.json"

    record = dict(payload)
    record["kind"] = "evaluation"
    record["race_code"] = race_code
    record.setdefault("race_date", iso_date)
    record.setdefault("frozen_at", datetime.now(tz=JST).isoformat(timespec="seconds"))
    if revision is not None and not record.get("revision_of"):
        base_eval = race_dir / "01_evaluation.json"
        if not base_eval.exists():
            raise FileNotFoundError(f"initial evaluation not found for revision: {base_eval}")
        base_data = json.loads(base_eval.read_text(encoding="utf-8"))
        record["revision_of"] = base_data.get("content_sha256")
    record["content_sha256"] = _canonical_sha256(record)
    _write_immutable_json(target, record)
    return {
        "path": str(target),
        "race_code": race_code,
        "frozen_at": record["frozen_at"],
        "content_sha256": record["content_sha256"],
    }


def freeze_bets(
    race_code: str,
    payload: dict[str, Any],
    *,
    forecasts_dir: Path = DEFAULT_FORECASTS_DIR,
    revision: int | None = None,
) -> dict[str, Any]:
    """凍結済み評価SHA-256を検証・紐付けて買い目候補を凍結保存する。"""

    race_dir, iso_date = _race_dir(forecasts_dir, race_code)
    suffix = _suffix_for_revision(revision)
    eval_path = race_dir / f"01_evaluation{suffix}.json"
    if revision is not None and not eval_path.exists():
        eval_path = race_dir / "01_evaluation.json"
    if not eval_path.exists():
        raise FileNotFoundError(f"must freeze 01_evaluation before freezing bets: {eval_path}")

    eval_data = json.loads(eval_path.read_text(encoding="utf-8"))
    eval_sha = str(eval_data.get("content_sha256") or "")
    if eval_sha != _canonical_sha256(eval_data):
        raise ValueError(f"evaluation content_sha256 verification failed: {eval_path}")

    target = race_dir / f"02_bets{suffix}.json"
    record = dict(payload)
    record["kind"] = "bets"
    record["race_code"] = race_code
    record.setdefault("race_date", iso_date)
    record["evaluation_file"] = eval_path.name
    record["evaluation_sha256"] = eval_sha
    record.setdefault("frozen_at", datetime.now(tz=JST).isoformat(timespec="seconds"))
    record["content_sha256"] = _canonical_sha256(record)
    _write_immutable_json(target, record)
    return {
        "path": str(target),
        "race_code": race_code,
        "evaluation_sha256": eval_sha,
        "frozen_at": record["frozen_at"],
        "content_sha256": record["content_sha256"],
    }


def record_review(
    race_code: str,
    payload: dict[str, Any],
    *,
    forecasts_dir: Path = DEFAULT_FORECASTS_DIR,
) -> dict[str, Any]:
    """確定後の照合レビューと候補仮説を凍結評価・買い目へ紐付けて記録する。"""

    race_dir, iso_date = _race_dir(forecasts_dir, race_code)
    eval_path = race_dir / "01_evaluation.json"
    if not eval_path.exists():
        raise FileNotFoundError(f"01_evaluation.json not found for post-race review: {eval_path}")
    eval_data = json.loads(eval_path.read_text(encoding="utf-8"))
    eval_sha = str(eval_data.get("content_sha256") or "")

    bets_path = race_dir / "02_bets.json"
    bets_sha: str | None = None
    if bets_path.exists():
        bets_data = json.loads(bets_path.read_text(encoding="utf-8"))
        bets_sha = str(bets_data.get("content_sha256") or "")

    errors = payload.get("error_categories") or []
    if not isinstance(errors, list) or any(err not in ERROR_CATEGORIES for err in errors):
        raise ValueError(f"error_categories must be a subset of {ERROR_CATEGORIES}")

    target = race_dir / "03_review.json"
    record = dict(payload)
    record["kind"] = "review"
    record["race_code"] = race_code
    record.setdefault("race_date", iso_date)
    record["evaluation_sha256"] = eval_sha
    if bets_sha is not None:
        record["bets_sha256"] = bets_sha
    record.setdefault("recorded_at", datetime.now(tz=JST).isoformat(timespec="seconds"))
    record["content_sha256"] = _canonical_sha256(record)
    _write_immutable_json(target, record)
    return {
        "path": str(target),
        "race_code": race_code,
        "evaluation_sha256": eval_sha,
        "bets_sha256": bets_sha,
        "content_sha256": record["content_sha256"],
    }


def _safe_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def summarize_reviews(forecasts_dir: Path = DEFAULT_FORECASTS_DIR) -> dict[str, Any]:
    """蓄積された全 03_review.json を横断集計し、採点成績・エラー分布・昇格候補仮説を返す。"""

    review_files = sorted(forecasts_dir.glob("*/*/03_review.json")) if forecasts_dir.exists() else []
    honmei_known = 0
    honmei_wins = 0
    top3_winner_known = 0
    top3_winner_hits = 0
    top3_count_known = 0
    top3_total_hits = 0
    settled_races = 0
    total_stake = 0
    total_payout = 0
    error_counts: dict[str, int] = dict.fromkeys(ERROR_CATEGORIES, 0)
    branch_role_counts: dict[str, int] = {}
    hypotheses_index: dict[str, dict[str, Any]] = {}

    for path in review_files:
        review = json.loads(path.read_text(encoding="utf-8"))
        race_date = str(review.get("race_date") or path.parent.parent.name)
        scores = review.get("evaluation_scores") if isinstance(review.get("evaluation_scores"), dict) else {}

        honmei_win = scores.get("honmei_win")
        if isinstance(honmei_win, bool):
            honmei_known += 1
            if honmei_win:
                honmei_wins += 1

        winner_in_top3 = scores.get("winner_in_selected_top3")
        if isinstance(winner_in_top3, bool):
            top3_winner_known += 1
            if winner_in_top3:
                top3_winner_hits += 1

        hits_in_top3 = _safe_int(scores.get("selected_top3_in_actual_top3_count"))
        if hits_in_top3 is not None:
            top3_count_known += 1
            top3_total_hits += hits_in_top3

        if scores.get("settled_bets_available") is True:
            stake = _safe_int(scores.get("total_stake_yen")) or 0
            payout = _safe_int(scores.get("total_payout_yen")) or 0
            if stake > 0:
                settled_races += 1
                total_stake += stake
                total_payout += payout

        for err in review.get("error_categories") or []:
            if err in error_counts:
                error_counts[err] += 1

        actual = review.get("actual_outcome") if isinstance(review.get("actual_outcome"), dict) else {}
        branch_role = str(review.get("realized_branch_role") or actual.get("realized_branch_role") or "").strip()
        if branch_role:
            branch_role_counts[branch_role] = branch_role_counts.get(branch_role, 0) + 1

        for hyp in review.get("candidate_hypotheses") or []:
            if not isinstance(hyp, dict):
                continue
            key = str(hyp.get("knowledge_id") or hyp.get("title") or "").strip()
            if not key:
                continue
            bucket = hypotheses_index.setdefault(
                key,
                {
                    "knowledge_id": key,
                    "title": hyp.get("title") or key,
                    "occurrences": 0,
                    "supported_count": 0,
                    "refuted_count": 0,
                    "inconclusive_count": 0,
                    "dates": set(),
                },
            )
            bucket["occurrences"] += 1
            bucket["dates"].add(race_date)
            status = str(hyp.get("status") or "").lower()
            if status == "supported":
                bucket["supported_count"] += 1
            elif status == "refuted":
                bucket["refuted_count"] += 1
            else:
                bucket["inconclusive_count"] += 1

    hypothesis_aggregates = [
        {
            "knowledge_id": item["knowledge_id"],
            "title": item["title"],
            "occurrences": item["occurrences"],
            "supported_count": item["supported_count"],
            "refuted_count": item["refuted_count"],
            "inconclusive_count": item["inconclusive_count"],
            "independent_days": len(item["dates"]),
            "promotion_candidate": item["supported_count"] >= 5 and len(item["dates"]) >= 3,
        }
        for item in sorted(
            hypotheses_index.values(),
            key=lambda x: (-x["supported_count"], -len(x["dates"]), x["knowledge_id"]),
        )
    ]

    return {
        "total_reviewed_races": len(review_files),
        "honmei_win_rate": round(honmei_wins / honmei_known, 4) if honmei_known else None,
        "top3_pick_winner_rate": round(top3_winner_hits / top3_winner_known, 4) if top3_winner_known else None,
        "avg_top3_pick_hits": round(top3_total_hits / top3_count_known, 3) if top3_count_known else None,
        "settled_bets_races": settled_races,
        "total_stake_yen": total_stake,
        "total_payout_yen": total_payout,
        "roi": round(total_payout / total_stake, 4) if total_stake > 0 else None,
        "error_counts": {k: v for k, v in error_counts.items() if v > 0},
        "tactical_branch_outcomes": branch_role_counts,
        "hypothesis_aggregates": hypothesis_aggregates,
    }


def _format_markdown_summary(summary: dict[str, Any]) -> str:
    lines = [
        "# Archive Forecast Review Summary",
        "",
        f"- Reviewed races: **{summary['total_reviewed_races']}**",
        f"- Honmei win rate: **{summary['honmei_win_rate']}**",
        f"- Winner in top 3 rate: **{summary['top3_pick_winner_rate']}**",
        f"- Avg selected top 3 hits: **{summary['avg_top3_pick_hits']}**",
        f"- Settled ROI ({summary['settled_bets_races']} races): **{summary['roi']}** "
        f"({summary['total_payout_yen']} / {summary['total_stake_yen']} JPY)",
        "",
        "## Error Diagnostics",
    ]
    if summary["error_counts"]:
        for key, count in summary["error_counts"].items():
            lines.append(f"- `{key}`: {count}")
    else:
        lines.append("- None recorded")
    lines.extend(["", "## Tactical Branch Realizations"])
    branch_outcomes = summary.get("tactical_branch_outcomes") or {}
    if branch_outcomes:
        for role, count in sorted(branch_outcomes.items()):
            lines.append(f"- `{role}`: {count}")
    else:
        lines.append("- None recorded")
    lines.extend(["", "## Candidate Hypotheses"])
    if summary["hypothesis_aggregates"]:
        for hyp in summary["hypothesis_aggregates"]:
            lines.append(
                f"- `{hyp['knowledge_id']}` ({hyp['title']}): occurrences={hyp['occurrences']}, "
                f"supported={hyp['supported_count']}, refuted={hyp['refuted_count']}, "
                f"days={hyp['independent_days']}, promotion_candidate={hyp['promotion_candidate']}"
            )
    else:
        lines.append("- None recorded")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage immutable race forecasts, bets, and review hypotheses.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_init = subparsers.add_parser("ensure-archive", help="Initialize archive/.gitignore and archive/forecasts/.")
    p_init.add_argument("--archive-dir", type=Path, default=DEFAULT_ARCHIVE_ROOT)

    p_eval = subparsers.add_parser("freeze-eval", help="Freeze market-blind evaluation JSON.")
    p_eval.add_argument("--race-code", required=True)
    p_eval.add_argument("--input", required=True)
    p_eval.add_argument("--revision", type=int, default=None)
    p_eval.add_argument("--archive-dir", type=Path, default=DEFAULT_FORECASTS_DIR)

    p_bets = subparsers.add_parser("freeze-bets", help="Freeze bet portfolio JSON linked to frozen evaluation.")
    p_bets.add_argument("--race-code", required=True)
    p_bets.add_argument("--input", required=True)
    p_bets.add_argument("--revision", type=int, default=None)
    p_bets.add_argument("--archive-dir", type=Path, default=DEFAULT_FORECASTS_DIR)

    p_rev = subparsers.add_parser("record-review", help="Record post-race review and candidate hypotheses.")
    p_rev.add_argument("--race-code", required=True)
    p_rev.add_argument("--input", required=True)
    p_rev.add_argument("--archive-dir", type=Path, default=DEFAULT_FORECASTS_DIR)

    p_sum = subparsers.add_parser("summarize", help="Summarize stored reviews and candidate hypotheses.")
    p_sum.add_argument("--archive-dir", type=Path, default=DEFAULT_FORECASTS_DIR)
    p_sum.add_argument("--format", choices=("json", "markdown"), default="json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "ensure-archive":
        result = ensure_archive(args.archive_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "freeze-eval":
        result = freeze_evaluation(
            args.race_code,
            _read_json_input(args.input),
            forecasts_dir=args.archive_dir,
            revision=args.revision,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "freeze-bets":
        result = freeze_bets(
            args.race_code,
            _read_json_input(args.input),
            forecasts_dir=args.archive_dir,
            revision=args.revision,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "record-review":
        result = record_review(
            args.race_code,
            _read_json_input(args.input),
            forecasts_dir=args.archive_dir,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    summary = summarize_reviews(args.archive_dir)
    if args.format == "markdown":
        print(_format_markdown_summary(summary), end="")
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
