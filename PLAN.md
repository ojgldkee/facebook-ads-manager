# Presela Ads Launcher – Build Plan

This is the plan the tool was built from. The running notes (API version, feature names Meta actually accepts, and how to operate it) are in the README. Where a name in this plan is not a real Marketing API field, the README says what is sent instead. The safety rules below still hold.

## 1. Goal

A personal tool for launching Facebook (Meta) ads in bulk from a spreadsheet, for the Shopify store shop.presela.com.

It must:

- Create campaigns, ad sets and ads in bulk from a CSV or Google Sheet.
- Turn OFF every Advantage+ creative enhancement (AI enhancements) automatically when each ad is created, then verify it.
- Name everything with one consistent pattern.
- Block bad ads before launch (price mismatches, broken rules).
- Create everything PAUSED, so the owner reviews and turns it on.
- Later: a daily performance report and stop-loss auto-pauses with a veto window.

## 2. Accounts and IDs (non-secret)

- Ad account: `act_1480509700094252` ("Presela Ad Account")
- Facebook Page: "Shop Presela" (look up the page ID with the API, `/me/accounts` or the ad account's promote pages)
- Instagram: @preselaofficial (look up the IG user ID)
- Pixel / dataset: `1197873579259925` ("Presela Main Pixel")
- Store: https://shop.presela.com (Shopify store `jz0znt-h1.myshopify.com`)
- Account time zone: verify with the API (assumed America/Los_Angeles)
- Currency: USD (budgets in cents: $25 = 2500)

## 3. Tech stack

- Python 3.11+
- `facebook-business` (official Meta Marketing API SDK), pinned to the current Graph API version
- `pandas`, `pydantic`, `requests`, `python-dotenv`
- Optional later: `gspread`, GitHub Actions cron

Checked 2026-12-18: Marketing API current version is **v27.0** (released 2026-11-04). SDK pin is `facebook-business==27.0.1`.

## 4. Secrets

`.env` only, listed in `.gitignore`. See `.env.example`. Never commit tokens.

## 5. Phases

- Phase 1: skeleton, config, Meta client, one paused ad, enhancements opted out and verified.
- Phase 2: rules, naming, `check` and `launch`, multi-row batches, two text options, logs.
- Phase 3: reporter with Shopify ROAS, VIP ROAS, flags, daily schedule.
- Phase 4: guard with veto, pause-only.
- Later, not built: Google Sheets input, hook generator, creative scoring, TikTok.

The live account test in `tests/test_enhancements.py` is skipped until `RUN_LIVE_ADS_TEST=1`. Run it before the first bulk launch. The build environment does not have a token, so that test was not executed here.

## 6. Hard safety rules

- Never commit `.env`, tokens, or customer data.
- Everything is created PAUSED. Activation only after a typed YES.
- Never change budgets, targeting, or payment settings on existing campaigns unless a command explicitly asks. No command asks.
- Never edit a live ad's creative. Create a new ad instead.
- Never delete anything. Pause only.
- Use catalog `1024189614092414` only if a catalog is ever needed.
- Never touch catalog `1123271050513865` (another store).
- Every API write is logged with the before/after state.
- FULL AUTO is not built. The guard cannot raise a budget or edit a creative.
- Never pause an ad, ad set, or campaign that is at or above breakeven.

## 7. Enhancement names

Do not send `standard_enhancements` (error 3858504).

Do not send `music`. Opt out with `asset_feed_spec.audios: []`.

Do not send `3d_animation`. The current field is `image_animation`.

Send `enroll_status: OPT_OUT` for each feature listed in `config/defaults.yaml`. That list adds the v27 documented features that were missing from the original starter list, including `product_extensions` (v27 can turn product showcase on when the field is omitted).
