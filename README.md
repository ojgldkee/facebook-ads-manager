# Presela Ads Launcher

Bulk-create **paused** Facebook ads for [shop.presela.com](https://shop.presela.com) from a CSV. Every Advantage+ creative enhancement is opted out when the creative is created, then read back. If anything is still enrolled, the ad stays paused and is marked `ENHANCEMENT_CHECK_FAILED`.

Nothing is ever deleted. Nothing is created `ACTIVE`. Budgets are not raised. Live creatives are not edited.

## What you run

```bash
python cli.py check  sheets/examples/seed_calendar_test1.csv
python cli.py launch sheets/examples/seed_calendar_test1.csv
python cli.py launch sheets/examples/seed_calendar_test1.csv --activate   # type YES
python cli.py report --date yesterday
python cli.py report --date yesterday --html          # also writes mobile dashboard data
python cli.py guard
python cli.py veto <action_id>
python cli.py whoami
```

`check` and `launch --dry-run` only run the rules. A single FAIL blocks the batch. Nothing is sent to Meta.

## Setup

Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Fill in `.env`. It is gitignored. Do not commit tokens.

### Meta token

1. Create an app at [developers.facebook.com](https://developers.facebook.com) and add the Marketing API product.
2. In Business Settings, create a System User.
3. Assign it the ad account `act_1480509700094252` (Presela Ad Account), the Shop Presela page, and the pixel `1197873579259925`.
4. Generate a non-expiring token with `ads_management`, `ads_read`, `business_management`, `pages_read_engagement`, `pages_show_list`, and `instagram_basic`.
5. Put that token in `META_ACCESS_TOKEN`.

Then:

```bash
python cli.py whoami
```

Copy the printed page id and Instagram user id (`@preselaofficial`) into `META_PAGE_ID` and `META_IG_USER_ID`. Confirm the timezone is `America/Los_Angeles`.

Graph API version is `v27.0` in `config/defaults.yaml` (Marketing API current as of November 2026). Change that one line when Meta ships the next version.

### Shopify token

Create a custom app on `jz0znt-h1.myshopify.com` with `read_products` and `read_orders`. Put the admin token in `SHOPIFY_ADMIN_TOKEN`.

### Before the first real launch

Put videos or images in `media/` (that folder is gitignored) and point `media_file` at them. Then run the paused enhancement test against the real account:

```bash
RUN_LIVE_ADS_TEST=1 pytest tests/test_enhancements.py -k live -s
```

It uploads a 1×1 image, creates a creative with every feature opted out, reads it back, and asserts nothing is enrolled. It does **not** create a delivering ad and it does **not** turn anything on. The creative is left in the account. Do not delete it from this tool; archive it in Ads Manager if you want it gone.

Do not bulk launch until that test passes.

## Sheet

One row is one ad. Rows that share `product` and `test` share one campaign and one ad set. See `sheets/launch_template.csv`.

| Column | Role |
| --- | --- |
| product, test, ad_code, angle, hook | Names |
| format | `video` or `image` |
| media_file | Local path, for example `media/seed_v2.mp4` |
| primary_text_1, primary_text_2 | Second text is optional |
| headline_1, headline_2 | Second headline is optional |
| description | No prices and no `$` |
| link | Must be `https://shop.presela.com/products/...` |
| price_in_ad | Dollars, must match Shopify |
| cta | `SHOP_NOW` |
| daily_budget | Dollars, per ad set. Hard max $25 unless you pass `--allow-over-25` |
| allow_urgency | `yes` or `no` |
| ai_media | Optional. `no` leaves the AI-media checkbox off |

Names:

- Campaign: `Seed Calendar | Sales | TOF | Test 1`
- Ad set: `Seed Calendar | Broad US | Test 1`
- Ad: `Seed Calendar | V2 | Gift Mom | The Gift That Grows`
- V1 is marked control: `Seed Calendar | V1 CONTROL | Gift Mom | The Gift That Grows`

## Defaults

Sales objective, ad-set budget, purchase optimization on pixel `1197873579259925`, impressions, lowest cost, US, 18–65+, Advantage+ audience, Advantage+ placements, 7-day click / 1-day view. Created paused.

Daily budget is cents at the API. `$25` is sent as `2500`.

Catalog `1024189614092414` is the only catalog this tool may use, and the normal launch does not use one. Catalog `1123271050513865` belongs to another store. Any write that mentions it is refused.

## Enhancements

`degrees_of_freedom_spec.creative_features_spec` sets every feature in `config/defaults.yaml` to `OPT_OUT`.

`standard_enhancements` is never sent. Meta returns error 3858504 if you send that retired bundle.

`music` is not a feature key. Music is turned off with `asset_feed_spec.audios: []`.

`3d_animation` is not a current feature key. Add animation is `image_animation`, and it is opted out.

`text_optimizations` opted out is "Optimize text per person" off. If a row has two primary texts or two headlines, those exact options are sent. The tool does not ask Meta to write new copy.

If Meta rejects one feature name, that name is logged, removed, and the creative is retried once. After the ad is created the creative is read back. Any `OPT_IN` leaves the ad paused and prints `ENHANCEMENT_CHECK_FAILED` in red.

The feature list was checked against the Marketing API v27 Advantage+ creative docs on 2026-12-18, including `product_extensions`, which v27 can turn on by default (product showcase).

## Rules

The batch stops when any row fails.

- Shopify price must match `price_in_ad`. Rounding down (`$9` for `$9.95`) only if `rules.allow_round_down` is true.
- Every dollar amount in the primary text and headlines must be `price_in_ad` or the compare-at price.
- Headlines contain the price, start with a capital, and are at least 4 words.
- Description has no price and no `$`.
- Primary text does not start with a price, "today only", or "sale". The price and the product link sit near the end. No "tap Shop Now".
- "TODAY ONLY", "ends today", and "last chance" need `allow_urgency=yes`.
- Banned claims (block by default): fake social proof, review counts, medical claims, "no drilling", Infinity Hoop, Furva, HiStrips.
- The link must return HTTP 200.
- The media file must exist and be under Meta's size limit. Aspect ratio is a warning.
- New ad sets over $25/day are blocked unless you pass `--allow-over-25`.
- A bundle that reads as more than 3 units or over $60 prints a warning.

## Launch safety

- Retries rate limits with backoff.
- Looks up an existing campaign or ad by exact name before creating, so a retry does not duplicate it.
- Reusing an existing campaign asks you to type `REUSE`, or you pass `--reuse-existing`. It does not change that campaign's budget, targeting, or status.
- `--activate` asks you to type `YES` (exactly). Enhancement failures stay paused.
- A live ad's creative is never edited. Create a new ad and pause the old one yourself if you need a replacement. This tool will not do the edit.
- Every write is appended to `logs/api_audit.jsonl` with before/after. Tokens are redacted. The launch summary is `logs/launch_<date>_<product>.json`.

## Report and guard

`python cli.py report --date yesterday` prints spend, impressions, CPM, link CTR, add to carts, checkouts, purchases, Meta revenue, Meta ROAS, cost per purchase, Shopify revenue, Shopify ROAS, and VIP ROAS.

VIP is a 10-day free trial, then $39.99 every 28 days, net about $38.53. By default those charges are assumed to already be inside Shopify, so they are not added twice. Profit uses the net figure when a VIP rebill is recognized. Set `costs` in `config/defaults.yaml` or profit stays blank.

Flags:

- $10 spent, link CTR under 1% after 1,000 impressions → pause ad
- $20 on an ad set and no add to carts → hook/page problem
- $35 on a campaign and no purchases → turn the campaign off
- Under breakeven ROAS two days → turn off
- Over breakeven two days → scale at most +20% (a note only)

Guard trust in config, starting at `WATCH`:

| Trust | Behavior |
| --- | --- |
| WATCH | Reads and sends the report |
| RECOMMEND | Says what it would pause, and why |
| ACT_WITH_VETO | Waits 30 minutes. `python cli.py veto <id>` cancels. Otherwise it pauses |
| FULL_AUTO | Refused. Not built |

The guard only pauses, and it will not pause an ad, ad set, or campaign at or above breakeven ROAS. It never changes a budget.

GitHub Actions: `.github/workflows/daily-report.yml` (15:00 UTC, 7:00am Pacific in winter) and `hourly-guard.yml`. Add the same names as repo secrets. Actions will not run until you do.

## Mobile profit dashboard (GitHub Pages)

A dark, phone-friendly profit view lives in `docs/`. It matches the style of a typical e-commerce profit tracker (big net-profit number, revenue / expenses / refunds, line chart).

1. Enable GitHub Pages: repo **Settings → Pages → Source: Deploy from a branch → Branch: main / docs**.
2. The page will be at `https://ojgldkee.github.io/facebook-ads-manager/`.
3. It ships with sample data so it looks finished immediately.
4. Once your Meta + Shopify tokens are working, refresh the numbers with:
   ```bash
   python cli.py report --date yesterday --html
   git add docs/data.json
   git commit -m "Update dashboard"
   git push
   ```
   The live page updates a minute or two later.

The page is static and contains no tokens.

## Tests

```bash
pytest
```

The live enhancement test is skipped unless `RUN_LIVE_ADS_TEST=1`.

## Layout

```
cli.py
config/defaults.yaml
sheets/launch_template.csv
sheets/examples/seed_calendar_test1.csv
src/config.py
src/meta_client.py
src/shopify_client.py
src/sheet_loader.py
src/rules.py
src/naming.py
src/enhancements.py
src/launcher.py
src/reporter.py
src/guard.py
docs/index.html          # mobile dashboard
docs/data.json           # dashboard numbers
tests/
```

`PLAN.md` is the original build plan.
