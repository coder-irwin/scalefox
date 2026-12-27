# Changelog

## v1.0.1
- First published release (v1.0.0 was tagged but not published: its Windows release check read the wrong
  setup counts - a test fix, no app change). Everything listed under v1.0.0 below.

## v1.0.0
- First public release.
- One-script install on Windows and macOS (own Python 3.12, nothing changed on the system), starts at login and
  restarts itself if it stops.
- Guided first-run setup: store accounts, sign-in in the store's own page, delivery addresses, cards, GST, payment
  defaults.
- Pick any store profile, delivery address and card for each order, single or bulk ("Address and card per profile").
  An address the store account does not have yet is added with the store's own form at checkout.
- Cards are saved with their CVV on this laptop only and filled in at the store's payment step automatically; you only
  type the bank's OTP. The store's "save card" offer is always declined. CVVs and card numbers never appear in logs or
  in Send-logs files.
- Every order waits for your Approve at the store's final step by default (untick "Approve each order myself" per run).
- Store safety checks: the final page must show the chosen address, quantity and price before anything is pressed;
  Pay is never pressed twice; an order whose result is unclear is never placed again; Cash on Delivery is checked as
  really selected; unpaid orders left on vivo, OPPO and Mi are shown as "Unpaid on store" and never repeated.
- One-click updates from published releases only: data backed up first, new version tested before it is used,
  automatic switch back on any problem.
- Light mode for normal laptops; store checks off by default.
- Send logs: a zip with recent activity, personal details masked (no payment-step screenshots), saved for you to send.
