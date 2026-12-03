"""The `steamy-boy` command line."""

import argparse
import logging

from steamy_boy import agent, db, evals, ingest
from steamy_boy.config import get_settings
from steamy_boy.llm.fallback import build_agent_model
from steamy_boy.steam.client import SteamClient, make_http_client

R1_TOLERANCE = 0.01
"""R1: the stored count must be within 1% of Steam's `total_reviews`."""


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="steamy-boy")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply pending database migrations")
    ingest_cmd = commands.add_parser("ingest", help="load a game's reviews and news from Steam")
    ingest_cmd.add_argument("--app-id", type=int, required=True, help="Steam app ID")
    ingest_cmd.add_argument(
        "--full",
        action="store_true",
        help="fetch every review and mark ones Steam no longer returns as deleted",
    )

    ask_cmd = commands.add_parser("ask", help="ask a question about a game's reviews")
    ask_cmd.add_argument("question")
    ask_cmd.add_argument("--app-id", type=int, required=True, help="Steam app ID")

    eval_cmd = commands.add_parser("eval", help="run the golden-question evals")
    eval_cmd.add_argument("--app-id", type=int, default=2742830, help="Steam app ID")
    eval_cmd.add_argument("--runs", type=int, default=3, help="times to ask each question")
    eval_cmd.add_argument("--question", help="run only the question with this ID")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per request is noise

    if args.command == "migrate":
        with db.connect() as conn:
            applied = db.migrate(conn)
        print(f"Applied: {', '.join(applied)}" if applied else "Database is up to date.")
    elif args.command == "ingest":
        with db.connect() as conn, make_http_client() as http:
            steam = SteamClient(http)
            reviews = ingest.ingest_reviews(conn, steam, args.app_id, full=args.full)
            news = ingest.ingest_news(conn, steam, args.app_id)
        print(reviews_summary(reviews))
        print(f"News: {news.pages} pages, {news.fetched} fetched, {news.written} new.")
    elif args.command == "ask":
        model = build_agent_model(get_settings())
        with db.connect() as conn:
            result = agent.ask(conn, model, args.app_id, args.question)
        print(answer_summary(result))
    elif args.command == "eval":
        model = build_agent_model(get_settings())
        questions = evals.load_questions()
        if args.question:
            questions = [q for q in questions if q.id == args.question]
            if not questions:
                raise SystemExit(f"No eval question with ID {args.question!r}")
        with db.connect() as conn:
            results = evals.run_evals(
                questions,
                lambda question: agent.ask(conn, model, args.app_id, question),
                runs=args.runs,
            )
        print(evals.report(results))


def reviews_summary(result: ingest.ReviewsResult) -> str:
    lines = [f"Reviews: {result.pages} pages, {result.fetched} fetched, {result.written} written."]
    if result.marked_deleted:
        lines.append(f"Marked {result.marked_deleted} as deleted (no longer on Steam).")
    if result.deletion_skipped:
        lines.append("Too many reviews missing from Steam, so none were marked deleted.")
    if result.steam_total:
        gap = abs(result.stored - result.steam_total) / result.steam_total
        verdict = "OK" if gap <= R1_TOLERANCE else "MORE THAN 1% OFF"
        lines.append(
            f"Stored {result.stored:,} of Steam's {result.steam_total:,} ({gap:.1%} gap): {verdict}"
        )
    return "\n".join(lines)


def answer_summary(result: agent.AgentAnswer) -> str:
    lines = [result.text, "", "Evidence:"]
    lines += [f"- {step.tool}({step.arguments}) -> {step.result}" for step in result.evidence]
    if not result.evidence:
        lines.append("- none (no tools called)")
    lines.append(
        f"\n{', '.join(dict.fromkeys(result.models))} | {result.input_tokens} in, "
        f"{result.output_tokens} out | ${result.cost_usd:.4f} | {result.latency_seconds:.1f}s"
    )
    return "\n".join(lines)
