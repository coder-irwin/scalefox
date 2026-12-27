# Changelog

## v1.0.0
- First public release.
- One-script install on Windows and macOS (own Python 3.12, nothing changed on the system), starts at login and
  restarts itself if it stops.
- Guided first-run setup: store accounts, sign-in in the store's own page, delivery addresses, cards (the CVV is never
  saved), GST, payment defaults.
- Every order waits for your Approve at the store's final step by default (untick "Approve each order myself" per run).
- One-click updates from published releases only: data backed up first, new version tested before it is used,
  automatic switch back on any problem.
- Light mode for normal laptops; store checks off by default.
- Send logs: a zip with recent activity, personal details masked, saved for you to send.
