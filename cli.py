#!/usr/bin/env python3
"""Presela ads launcher.

Everything is created PAUSED. Activation requires typing YES.
"""

from __future__ import annotations

import argparse
import sys

from src.config import ROOT, ConfigError, load_config, require_secret
from src.guard import GuardError, run_guard, veto
from src.launcher import LaunchBlocked, http_link_check, launch, run_checks, shopify_price_lookup
from src.meta_client import MetaClient, SafetyError
from src.reporter import build_report, format_report, post_webhook, previous_day, write_dashboard_json
from src.rules import batch_ok, format_table
from src.sheet_loader import SheetError, load_sheet
from src.shopify_client import ShopifyError, day_bounds


def _config():
    try:
        return load_config()
    except ConfigError as exc:
        print(exc)
        sys.exit(2)


def _print_summary(summary: dict) -> None:
    for campaign in summary.get("campaigns") or []:
        print(f"Campaign {campaign['name']}  {campaign['id']}  {campaign['status']}")
        adset = campaign["adset"]
        print(f"  Ad set {adset['name']}  {adset['id']}  ${adset['daily_budget']}/day")
        for ad in campaign["ads"]:
            mark = ad.get("enhancements") or ad.get("status")
            print(f"  Ad {ad.get('name')}  {ad.get('id', '-')}  {mark}")
            if ad.get("link"):
                print(f"    {ad['link']}")
            if ad.get("error"):
                print(f"    {ad['error']}")
    if summary.get("failures"):
        print("\033[31mSome ads were not created. See the log.\033[0m")
    if summary.get("log"):
        print(f"Log {summary['log']}")


def cmd_check(args: argparse.Namespace) -> int:
    cfg = _config()
    try:
        rows = load_sheet(args.sheet)
    except SheetError as exc:
        print(exc)
        return 2
    if not cfg["secrets"]["shopify_admin_token"]:
        print("SHOPIFY_ADMIN_TOKEN is empty. Price check cannot run.")
        return 2

    def prices(handle: str):
        return shopify_price_lookup(cfg)(handle)

    results = run_checks(rows, cfg, prices, http_link_check, ROOT, args.allow_over_25)
    print(format_table(results))
    return 0 if batch_ok(results) else 1


def cmd_launch(args: argparse.Namespace) -> int:
    cfg = _config()
    if args.dry_run:
        return cmd_check(args)
    try:
        require_secret(cfg, "meta_access_token")
        require_secret(cfg, "shopify_admin_token")
    except ConfigError as exc:
        print(exc)
        return 2
    try:
        rows = load_sheet(args.sheet)
    except SheetError as exc:
        print(exc)
        return 2
    results = run_checks(
        rows,
        cfg,
        shopify_price_lookup(cfg),
        http_link_check,
        ROOT,
        args.allow_over_25,
    )
    print(format_table(results))
    if not batch_ok(results):
        print("Nothing was created.")
        return 1
    reuse = None
    if args.reuse_existing:
        reuse = True
    elif args.fail_if_exists:
        reuse = False
    audit = ROOT / "logs" / "api_audit.jsonl"
    try:
        client = MetaClient(cfg, audit)
        summary = launch(
            rows,
            results,
            cfg,
            client,
            ROOT,
            reuse_existing=reuse,
            activate=args.activate,
        )
    except (LaunchBlocked, SafetyError, ConfigError) as exc:
        print(exc)
        return 1
    _print_summary(summary)
    return 1 if summary.get("failures") else 0


def _collect_report(cfg: dict, day: str) -> dict:
    zone = cfg["account"].get("timezone") or "America/Los_Angeles"
    target = day
    if day == "yesterday":
        start, _end = day_bounds("yesterday", zone)
        target = start.date().isoformat()
    prior = previous_day(day, zone)
    client = MetaClient(cfg, ROOT / "logs" / "api_audit.jsonl")
    ads = client.insights("ad", target, target)
    campaigns = client.insights("campaign", target, target)
    previous = client.insights("campaign", prior, prior)
    from src.shopify_client import ShopifyClient

    shop = ShopifyClient(
        cfg["account"]["shopify_store"],
        cfg["secrets"]["shopify_admin_token"],
        cfg.get("shopify_api_version") or "2026-10",
    )
    start, end = day_bounds(target, zone)
    orders = shop.orders_between(start, end)
    return build_report(cfg, ads, campaigns, previous, orders, target)


def cmd_report(args: argparse.Namespace) -> int:
    cfg = _config()
    try:
        require_secret(cfg, "meta_access_token")
        require_secret(cfg, "shopify_admin_token")
        report = _collect_report(cfg, args.date)
    except (ConfigError, ShopifyError, SafetyError) as exc:
        print(exc)
        return 2
    text = format_report(report)
    print(text)
    if args.html:
        path = write_dashboard_json(report)
        print(f"\nWrote mobile dashboard data to {path}")
        print("Push docs/data.json to GitHub to update the live page.")
    post_webhook(cfg["secrets"].get("alert_webhook_url", ""), text)
    return 0


def cmd_guard(args: argparse.Namespace) -> int:
    cfg = _config()
    try:
        report = _collect_report(cfg, args.date)
    except (ConfigError, ShopifyError, SafetyError) as exc:
        print(exc)
        return 2
    client = None
    if ((cfg.get("guard") or {}).get("trust") or "").upper() == "ACT_WITH_VETO":
        client = MetaClient(cfg, ROOT / "logs" / "api_audit.jsonl")
    try:
        result = run_guard(cfg, report, client=client)
    except GuardError as exc:
        print(exc)
        return 2
    print(format_report(report))
    print("")
    for message in result["messages"]:
        print(message)
    text = "\n".join(result["messages"])
    post_webhook(cfg["secrets"].get("alert_webhook_url", ""), text)
    return 0


def cmd_veto(args: argparse.Namespace) -> int:
    try:
        action = veto(args.action_id)
    except GuardError as exc:
        print(exc)
        return 1
    print(f"Vetoed {action['id']} ({action['object_name']}). It will not be paused.")
    return 0


def cmd_whoami(_args: argparse.Namespace) -> int:
    cfg = _config()
    try:
        client = MetaClient(cfg, ROOT / "logs" / "api_audit.jsonl")
        info = client.account_info()
        found = client.lookup_page_and_instagram()
    except (ConfigError, SafetyError) as exc:
        print(exc)
        return 2
    print(f"Ad account {info.get('name')}  {cfg['account']['ad_account_id']}")
    print(f"Timezone {info.get('timezone_name')}  currency {info.get('currency')}")
    print(f"Page id {found.get('page_id') or '(not found — check the page name and token)'}")
    print(f"Instagram user id {found.get('ig_user_id') or '(not found)'}")
    print("Put the page id and Instagram id in .env as META_PAGE_ID and META_IG_USER_ID.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Presela ads launcher")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="run pre-launch rules only")
    check.add_argument("sheet")
    check.add_argument("--allow-over-25", action="store_true")
    check.set_defaults(func=cmd_check)

    launch_cmd = sub.add_parser("launch", help="create paused campaigns, ad sets, and ads")
    launch_cmd.add_argument("sheet")
    launch_cmd.add_argument("--allow-over-25", action="store_true")
    launch_cmd.add_argument("--dry-run", action="store_true")
    launch_cmd.add_argument("--activate", action="store_true")
    launch_cmd.add_argument("--reuse-existing", action="store_true")
    launch_cmd.add_argument("--fail-if-exists", action="store_true")
    launch_cmd.set_defaults(func=cmd_launch)

    report = sub.add_parser("report", help="daily performance report")
    report.add_argument("--date", default="yesterday")
    report.add_argument("--html", action="store_true", help="write mobile dashboard JSON to docs/data.json")
    report.set_defaults(func=cmd_report)

    guard = sub.add_parser("guard", help="stop-loss. Pause only, and only after the veto window.")
    guard.add_argument("--date", default="yesterday")
    guard.set_defaults(func=cmd_guard)

    veto_cmd = sub.add_parser("veto", help="cancel a pending pause")
    veto_cmd.add_argument("action_id")
    veto_cmd.set_defaults(func=cmd_veto)

    who = sub.add_parser("whoami", help="print account timezone, page id, and Instagram id")
    who.set_defaults(func=cmd_whoami)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
