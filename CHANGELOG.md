# Changelog

## [0.12.1](https://github.com/1godfrey/nba-analytics-platform/compare/v0.12.0...v0.12.1) (2026-12-09)


### Bug Fixes

* **ec2:** ignore public IP drift while the instance is stopped ([cfa4b8a](https://github.com/1godfrey/nba-analytics-platform/commit/cfa4b8a554d3b5e39a3f22799199677d953fa232))
* **ec2:** ignore public IP drift while the instance is stopped ([7764c0f](https://github.com/1godfrey/nba-analytics-platform/commit/7764c0f69d7a3f18fe004ee96747e4d93f19ffb3))

## [0.12.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.11.0...v0.12.0) (2026-12-09)


### Features

* **snowflake:** Record export result in task return value ([5b8d025](https://github.com/1godfrey/nba-analytics-platform/commit/5b8d025efddae49c6ea3c4e99a5978f83d7696a5))
* **snowflake:** record export result in task return value; docs: describe live architecture ([6565137](https://github.com/1godfrey/nba-analytics-platform/commit/6565137c935089b267b669c1272045ef59e4796f))

## [0.11.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.10.1...v0.11.0) (2026-12-09)


### Features

* **frontend:** arena-night redesign with stat accents and animations ([eb92489](https://github.com/1godfrey/nba-analytics-platform/commit/eb92489206173831d0c71c51bbd95202bcaa97e1))
* **frontend:** Arena-night redesign with stat accents and animations ([f469615](https://github.com/1godfrey/nba-analytics-platform/commit/f469615980c891f33cfce0e3d841c0eefc0d6010))

## [0.10.1](https://github.com/1godfrey/nba-analytics-platform/compare/v0.10.0...v0.10.1) (2026-12-09)


### Bug Fixes

* **frontend:** compare the Vercel ignored build step with the last de… ([4f5f622](https://github.com/1godfrey/nba-analytics-platform/commit/4f5f6224b526e06b987f6bb048891aa8a5368c19))
* **frontend:** compare the Vercel ignored build step with the last deployed commit, not HEAD^ ([7fd8b88](https://github.com/1godfrey/nba-analytics-platform/commit/7fd8b88e13abf4c40c7857b132210e62fca42b63))

## [0.10.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.9.0...v0.10.0) (2026-12-09)


### Features

* leaderboards frontend (Vite + React + D3) for Vercel ([8ba2388](https://github.com/1godfrey/nba-analytics-platform/commit/8ba23888e3970fe5a0438a68a2f0f2a079ace7cc))
* Leaderboards frontend (Vite + React + D3) for Vercel ([c949faa](https://github.com/1godfrey/nba-analytics-platform/commit/c949faa97c3d37b1b5f0ba703788e452a89150fe))

## [0.9.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.8.0...v0.9.0) (2026-12-09)


### Features

* Public static JSON export of leaderboards ([8dfea1c](https://github.com/1godfrey/nba-analytics-platform/commit/8dfea1c01e268a233db141a113c711f38b599f5e))
* public static JSON export of leaderboards (S3 + CloudFront, Snowflake unload task) ([b389ddf](https://github.com/1godfrey/nba-analytics-platform/commit/b389ddf3d467a0d0835a29dc030521588fe1c0ab))

## [0.8.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.7.1...v0.8.0) (2026-12-09)


### Features

* dbt leaderboards over the published Snowflake data ([54513a3](https://github.com/1godfrey/nba-analytics-platform/commit/54513a3e776918f7d2df028ac236c083ddd5af0e))
* Dbt leaderboards over the published Snowflake data ([0475e56](https://github.com/1godfrey/nba-analytics-platform/commit/0475e5616ba2233a09a5d70b2231be881ce5e402))


### Bug Fixes

* commit the dbt profile (env_var references only) so CI can run dbt parse ([a1fe938](https://github.com/1godfrey/nba-analytics-platform/commit/a1fe93814be029df269fe2b7080e9669176c9872))

## [0.7.1](https://github.com/1godfrey/nba-analytics-platform/compare/v0.7.0...v0.7.1) (2026-12-09)


### Bug Fixes

* set Snowflake error_integration on the root load task only ([9c6e030](https://github.com/1godfrey/nba-analytics-platform/commit/9c6e030b9739a846f7c89c64e01eb9b84b9a73a6))
* set Snowflake error_integration on the root load task only ([4651868](https://github.com/1godfrey/nba-analytics-platform/commit/46518682e9f7b15524bb21d7589a6d737ae28a9b))

## [0.7.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.6.0...v0.7.0) (2026-12-09)


### Features

* email alerts for failed or missing ingestion runs and Snowflake load errors ([22aacca](https://github.com/1godfrey/nba-analytics-platform/commit/22aacca8cb0cacc11e66c9a931537cc32a32ac79))
* Email alerts for failures or errors ([0fc9d24](https://github.com/1godfrey/nba-analytics-platform/commit/0fc9d245a1b0e079beac8ec1fab01c9dcc94d57a))

## [0.6.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.5.1...v0.6.0) (2026-12-09)


### Features

* add Snowflake warehouse layer over published S3 data ([b3b18ad](https://github.com/1godfrey/nba-analytics-platform/commit/b3b18adaf884cf697862141fb83dc4ab2fcad2b6))
* add Snowflake warehouse layer over published S3 data ([7167995](https://github.com/1godfrey/nba-analytics-platform/commit/716799548588e4e044b744feb380421fecedd41c))

## [0.5.1](https://github.com/1godfrey/nba-analytics-platform/compare/v0.5.0...v0.5.1) (2026-12-08)


### Bug Fixes

* Schedule daily ingestion documentation ([15fd804](https://github.com/1godfrey/nba-analytics-platform/commit/15fd804cc2d981149dab86762a59390169f82472))
* Schedule daily ingestion documentation ([0d15e25](https://github.com/1godfrey/nba-analytics-platform/commit/0d15e25e5cd47559456e90e995cbb473cc95481f))

## [0.5.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.4.0...v0.5.0) (2026-12-08)


### Features

* scheduled daily ingestion (EventBridge start 09:00 America/Chicago, host timer, auto-stop) ([ec626ff](https://github.com/1godfrey/nba-analytics-platform/commit/ec626ffe6f02795d103c6b18abc630f726fdda54))
* Scheduled daily ingestion (EventBridge) ([a378062](https://github.com/1godfrey/nba-analytics-platform/commit/a378062b1f6bdba8e8b437c32d34f652afb60697))


### Bug Fixes

* pin scheduler role trust to a project schedule group ([ccfb246](https://github.com/1godfrey/nba-analytics-platform/commit/ccfb2467085426c598af343e0655f287c6e6b407))
* Pin scheduler role trust to a project schedule group ([ca4c10f](https://github.com/1godfrey/nba-analytics-platform/commit/ca4c10f6772c74dfb5b7f2c923f319cd5c835447))

## [0.4.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.3.1...v0.4.0) (2026-12-08)


### Features

* Step 4 documentation ([2c89e0f](https://github.com/1godfrey/nba-analytics-platform/commit/2c89e0f109378abc14bc5681db33402ba14e64a3))

## [0.3.1](https://github.com/1godfrey/nba-analytics-platform/compare/v0.3.0...v0.3.1) (2026-12-08)


### Bug Fixes

* Update documentation ([d8188c8](https://github.com/1godfrey/nba-analytics-platform/commit/d8188c8ea688b83f9feb42290169984fa428de6a))
* Update documentation ([77caced](https://github.com/1godfrey/nba-analytics-platform/commit/77caced94854d26d7359c244949a23d12523c3cc))

## [0.3.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.2.0...v0.3.0) (2026-12-08)


### Features

* Phase 3 - S3 ingestion ([4bcb3fe](https://github.com/1godfrey/nba-analytics-platform/commit/4bcb3fe846100f10f3275ddc44ffed11e2880f08))
* Phase 3 - S3 ingestion ([180351a](https://github.com/1godfrey/nba-analytics-platform/commit/180351a3966b18025937ff38fdf8e7fcdd90c41a))

## [0.2.0](https://github.com/1godfrey/nba-analytics-platform/compare/v0.1.0...v0.2.0) (2026-12-08)


### Features

* Phase 1: local NBA box-score ingestion with closeout hardening ([97ce24a](https://github.com/1godfrey/nba-analytics-platform/commit/97ce24a721571de29282643f1d0676a5b6975d0b))
* Trigger terraform through PR ([8359fb9](https://github.com/1godfrey/nba-analytics-platform/commit/8359fb9bd5e9094d0ad73115a18d53974846f867))
* Trigger terraform through PR ([2144e5b](https://github.com/1godfrey/nba-analytics-platform/commit/2144e5b48af4f55f29fa9e05f9913c2ec64bfee9))


### Bug Fixes

* Configure release please semver ([fa5e16e](https://github.com/1godfrey/nba-analytics-platform/commit/fa5e16e6c9f1e0e74d0c1d88cf9b9412417493fd))
* Configure release please semver ([be0905e](https://github.com/1godfrey/nba-analytics-platform/commit/be0905e2161bf9ddc947151687bcf7a81bae504e))
* Github OIDC and CICD updates ([1debca3](https://github.com/1godfrey/nba-analytics-platform/commit/1debca30284a77d6bf97496c278b4235cea4bca2))
