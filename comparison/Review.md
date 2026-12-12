# ChainSight · Design and release review

[Open the public preview](https://chain-sight-one.vercel.app/) · [Compare designs locally](http://127.0.0.1:8000/comparison/?from=previous#home) · [Download the offline viewer](ChainSight.html)

The viewer contains 18 linked screen captures. Select **Original** for the first GitHub version or **Previous design** for the photographic homepage. Screens without an earlier equivalent open in After mode. Use the live app to rotate the globe or change records.

## Landing page

![Comparison of the original homepage and the interactive globe design](home.png)

The globe shows seven sample routes, supports dragging and keyboard navigation, and respects reduced-motion preferences. The main action opens a private sample workspace.

## Dashboard

![Original and current operations dashboard side by side](dashboard.png)

The daily workflow starts with low stock, upcoming deliveries and late purchase orders. Outstanding quantities are separate from on-hand stock. A missed delivery stays visible but cannot suppress a shortage. Review options before ordering a replacement.

## Changes since the previous review

| Finding | Resolution |
| --- | --- |
| Separate accounts could not work together | Email-bound invitation codes, owners, editors, viewers and revocation |
| A purchase order had no supplier correspondence | Draft review, explicit send, recipient checks, submission protection and history |
| Stock had no location | Warehouse balances, transfers, receipt destinations and allocation validation |
| Entered supplier rates looked like observed results | Completed delivery counts take precedence over labelled estimates |
| Synthetic testing could be mistaken for field accuracy | Insights compares early estimates against original delivery promises as eligible orders close |
| SQLite could not verify concurrent receiving | A PostgreSQL regression test submits overlapping receipts against one order |
| Demo creation performed unbounded cleanup | Request limits and a dedicated cleanup command |

## Verification on 12 December 2026

The local PostgreSQL 17 run passed 70 automated tests. A Chromium journey used two fresh accounts, verified email, created a supplier, tested member access and recorded a 100-unit order in deliveries of 40 and 60. Starting stock of 4 became 104. A local mail server captured messages without external delivery.

A 5,000-row import completed in 4.83 seconds with every stock count verified. Six concurrent local clients issued 60 reads, with a median of 73 ms and a 95th percentile of 184 ms. These figures measure the Django test client and local database. They exclude the public network and hosting environment.

A layout sweep checked 16 routes at six widths from 320 to 1,920 CSS pixels. No page-level horizontal overflow occurred. A desktop browser emulating screen sizes cannot establish physical-device performance or accessibility conformance.

## Release boundary

The hosted preview is temporary. Durable PostgreSQL, external email and identity providers are not connected there. Live delivery accuracy, real visitor conversion, independent user preference and production capacity remain unmeasured. See [deployment requirements](../README.md#deployment).
