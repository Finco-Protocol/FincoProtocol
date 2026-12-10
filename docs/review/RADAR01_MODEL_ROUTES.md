# Model route inventory for Radar cutover

| Surface | Normal Model navigation and flag `FINCO_MOUNT_RADAR=0` | Rollback with flag `1` |
| --- | --- | --- |
| `/`, `/library`, `/v2/model-react` and workspace | Model library, projects and project-finance workflows | Same Model navigation |
| `/docs`, `/api`, `/api/docs`, `/api/openapi.json`, `/roadmap` | Model and verification content. Swagger uses the Model v1 router | Same discovery |
| `/verify`, public verification and signing keys, internal auth introspection | Existing verification and authentication policies | Same policies |
| `/radar/**`, `/crypto/**`, `/yield/**` and their v1 and v1.1 market-data APIs | 404 for retired routes | Historical routes and market-local links for emergency access |
| `/v2/non-model` | 404 even with `FINCO_NONMODEL_PREVIEW=1` | Original preview flag still applies. Synthetic Concept B hash routes have no backend market authorities |
| `/static/radar/**`, `/static/css/yield.css`, `/static/react/finco-nonmodel.{js,css}` | 404 | Available for the legacy pages |

The canonical React Model bundle is built independently of Concept B. The Concept B source and checked-in bundle are retained for rollback. The synthetic Radar R3 verification corpus still uses the existing deterministic local validation code when requested. It provides no live market data.

For cutover, the release operator verifies standalone Radar and changes `FINCO_MOUNT_RADAR` to `0` in the Model web and API processes. The default continues to be `1` during coexistence. Restore `1` and restart the two Model processes to restore direct legacy routes. Model's landing page and application navigation stay focused on financial modelling in both modes.

The Model nginx candidates send rollback-only asset paths through the same application flag before the generic static alias. Verify HTTP 404 through the active gateway, including a fresh browser without previously cached legacy bundles.
