# Azure Static Web Apps workflows

Reusable GitHub workflows that deploy an [Azure Static Web App](https://learn.microsoft.com/azure/static-web-apps/)
and manage its preview environments, with one entry point per hosting plan:

| Workflow | Plan | Previews |
|---|---|---|
| [`free.yml`](.github/workflows/free.yml) | Free | up to 3 |
| [`standard.yml`](.github/workflows/standard.yml) | Standard | up to 10 |

Both deploy production on pushes to the production branch and a preview for every other branch and
pull request. Optional Azure features, enabled when you provide an Azure login:

- **Preview limit**: fail with a clear message when every preview slot is in use, or delete the
  least recently updated preview (`preview-limit-policy: delete-oldest`).
- **Storage CORS**: allow each preview's address in a storage account (for browser uploads) and
  remove addresses of previews that no longer exist.
- **Settings promotion**: on production deployments, add approved non-secret settings from the
  `develop` environment that production lacks (add-only; existing production values and secrets
  stay as they are). Nothing is copied into `develop` or previews.
- **Cleanup**: when a pull request is merged, delete its branch's preview.
- **Standard only**: link an API backend (Function App, App Service, Container App or API
  Management) to production and to branch previews, and set preview settings from a Key Vault.

Without the Azure login, the workflows still deploy production and previews and close pull request
previews.

## Plan capabilities

| | Free | Standard |
|---|---|---|
| Preview environments | 3 | 10 |
| APIs | Managed Functions (HTTP triggers only) | Managed, or a linked backend (not on pull request environments) |
| Sign-in | Preconfigured GitHub and Microsoft providers | Also custom providers |
| Managed identity / Key Vault references | No | Static Web App identity; Key Vault references in production with linked backends |
| Password protection, IP restrictions, private endpoints | No | Yes (configure on the resource) |

Separate Azure resources your app uses, such as a background Function App, can use managed
identity and Key Vault on either plan.

## Quick start

```yaml
name: Azure Static Web Apps CI/CD

on:
  push:
    branches: [main, 'feature/**']
  pull_request:
    types: [opened, synchronize, reopened, closed]
    branches: [main]

permissions:
  contents: read
  pull-requests: write # preview URL comments
  id-token: write # Azure OIDC login (optional features)

jobs:
  swa:
    uses: jamesconsultingllc/swa-workflows/.github/workflows/free.yml@<commit-sha>
    with:
      api-location: api
      output-location: dist
      static-web-app-name: ${{ vars.AZURE_STATIC_WEB_APP_NAME }}
      resource-group: ${{ vars.AZURE_RESOURCE_GROUP }}
      preview-limit-policy: delete-oldest
    secrets:
      static-web-apps-token: ${{ secrets.AZURE_STATIC_WEB_APPS_API_TOKEN }}
      azure-client-id: ${{ secrets.AZURE_CLIENT_ID }}
      azure-tenant-id: ${{ secrets.AZURE_TENANT_ID }}
      azure-subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}
```

Pin the workflow to a commit SHA. For the Standard plan, use `standard.yml`; it accepts the same
inputs plus the Standard-only ones below.

## Deploy prebuilt artifacts

`free.yml`, `standard.yml` and the shared `swa.yml` accept the optional string input
`artifact-name`, defaulting to `''`. Leave it empty to keep the existing source checkout and build
behavior, including the source-mode path defaults.

Set `artifact-name` to an exact artifact name, without leading or trailing whitespace, to deploy
output built by an earlier job in the **same caller workflow run**. The workflow downloads only that
artifact with `actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093` (v4.3.0).
There is no cross-run, repository or token override. The caller source checkout is skipped; a fresh,
isolated directory inside the workspace holds the artifact so the deployment Docker container can
mount it. A missing artifact or invalid output fails deployment; there is no fallback to a source
build.

- Set `app-location` to the deploy-ready frontend directory inside the artifact, usually `app`.
  `/` or `.` selects the artifact root. The selected app directory must exist and contain files.
- Set `api-location` to the published Functions directory, usually `api`, which must contain
  `host.json`. Leave it empty for no managed API.
- Output paths must be relative to the artifact root (with `/` as the root alias above), with no
  parent traversal or escape outside that root.
- `output-location` is ignored and forced empty. Both `skip_app_build` and `skip_api_build` are set
  to `true`; no source build runs in the reusable workflow.
- In artifact mode, `environment-marker-file` is artifact-root-relative and must be **inside the
  selected app or API output**, for example `api/deployment-environment.json`. It is written after
  download and before deployment with `{"environment":"production"}` or `{"environment":"preview"}`.
  Only a push to `production-branch` is production. In source mode, the marker remains
  checkout-relative and is written before the build.

`DEPLOY_ENVIRONMENT` and `VITE_DEPLOY_ENVIRONMENT` set by the reusable workflow cannot rewrite a
prebuilt frontend bundle. Choose frontend environment values in the caller's build job using the
same production test: a push to `production-branch`. If that branch changes, update the caller's
build test too.

Preview limits, settings promotion, cleanup, and the `production`/`preview` GitHub environments
used for OpenID Connect (OIDC) authentication behave the same in artifact mode.

### Caller build and deployment example

Replace the build/publish comments below with commands for your project's toolchains and output
paths. Stage only fresh, deploy-ready `app/` and `api/` output, not source. Authenticate private feeds
only in the caller's build job; never pass `AZURE_ARTIFACTS_PAT` or a private `.npmrc` to the reusable
workflow.

Inspect the staging tree before upload. Never upload the entire repository or credential-bearing
`.npmrc`, `.env` or local settings files. The exclusions below are safeguards, not a substitute for
inspection. `include-hidden-files: true` preserves the `.azurefunctions` content required by .NET
isolated Functions, so reviewing hidden files is especially important.

```yaml
name: Deploy prebuilt Static Web App

on:
  push:
    branches: [main, develop, 'feature/**']
  pull_request:
    types: [opened, synchronize, reopened, closed]
    branches: [main, develop]

permissions:
  contents: read
  pull-requests: write

jobs:
  build:
    if: github.event_name != 'pull_request' || github.event.action != 'closed'
    runs-on: ubuntu-latest
    env:
      DEPLOY_ENVIRONMENT: ${{ (github.event_name == 'push' && github.ref == 'refs/heads/main') && 'production' || 'preview' }}
      VITE_DEPLOY_ENVIRONMENT: ${{ (github.event_name == 'push' && github.ref == 'refs/heads/main') && 'production' || 'preview' }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - name: Build and stage deployment output
        shell: bash
        run: |
          set -euo pipefail
          rm -rf .swa-deploy
          mkdir -p .swa-deploy/app .swa-deploy/api
          # Set up project toolchains and authenticate private feeds in this job.
          # Run your project's frontend build and Functions publish commands.
          # Copy only fresh frontend output into .swa-deploy/app/.
          # Copy only published Functions output into .swa-deploy/api/,
          # including host.json and hidden .azurefunctions content.
          # Inspect .swa-deploy/ for credentials before upload.
          test -n "$(find .swa-deploy/app -type f -print -quit)"
          test -f .swa-deploy/api/host.json
      - name: Upload deployment output
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        with:
          name: swa-deploy
          path: |
            .swa-deploy/
            !.swa-deploy/**/.npmrc
            !.swa-deploy/**/.env*
            !.swa-deploy/**/local.settings.json
            !.swa-deploy/**/.git/**
          include-hidden-files: true
          if-no-files-found: error

  swa:
    needs: build
    if: >-
      ${{ !cancelled() &&
          ((github.event_name == 'pull_request' && github.event.action == 'closed') ||
           needs.build.result == 'success') }}
    uses: jamesconsultingllc/swa-workflows/.github/workflows/free.yml@<commit-sha>
    with:
      artifact-name: swa-deploy
      app-location: app
      api-location: api
      production-branch: main
      environment-marker-file: api/deployment-environment.json
    secrets:
      static-web-apps-token: ${{ secrets.AZURE_STATIC_WEB_APPS_API_TOKEN }}
```

The output checks intentionally fail until the project-specific build and staging commands are
added. For a frontend-only app, omit API staging and its check, leave `api-location` empty, and put
any marker inside `app/`. The reusable job's guard allows closed pull request cleanup even when
`build` is skipped, permits deployment only after a successful build, and does not run after
cancellation. Optional Azure features use the same resource inputs, OIDC secrets and
`id-token: write` permission shown in the quick start; do not pass build-feed credentials.

## Promote develop settings to production

Develop is the source and production is the target. This workflow only ever moves settings from the
Static Web Apps `develop` environment to production: it never copies from production, into
`develop` or into a preview, and there is no two-way mode. (Azure itself may seed a new preview from
production; that is platform behaviour, not something this workflow does.) The workflow doesn't
decide what is secret: it promotes exactly the keys you approve, so approve only non-secret
settings and update secrets in production by hand.

```yaml
jobs:
  swa:
    uses: jamesconsultingllc/swa-workflows/.github/workflows/standard.yml@<commit-sha>
    with:
      static-web-app-name: ${{ vars.AZURE_STATIC_WEB_APP_NAME }}
      resource-group: ${{ vars.AZURE_RESOURCE_GROUP }}
      promote-settings: true
      promote-setting-keys: |
        PUBLIC_API_BASE_URL
        FEATURE_CHECKOUT
    secrets:
      static-web-apps-token: ${{ secrets.AZURE_STATIC_WEB_APPS_API_TOKEN }}
      azure-client-id: ${{ secrets.AZURE_CLIENT_ID }}
      azure-tenant-id: ${{ secrets.AZURE_TENANT_ID }}
      azure-subscription-id: ${{ secrets.AZURE_SUBSCRIPTION_ID }}
```

- **When it runs**: only for a push to `production-branch`, before that production deployment so the
  release finds its settings. Preview, pull request and other runs never read or write settings for
  this feature. If it can't run (for example the Azure inputs or secrets are missing), the
  production deployment fails; it is never skipped silently.
- **Source**: the existing environment named exactly `develop`, which is the preview a push to the
  `develop` branch deploys. There is no name matching: a missing `develop` environment, or any
  failure reading settings, fails the deployment. Preview-limit eviction and merged-branch cleanup
  never delete `develop`, even when a particular caller has promotion disabled, because another
  caller may use the same Static Web App for promotion. `production-branch` can't be `develop`.
- **Allowlist**: `promote-setting-keys` lists exact setting names, one per line or comma-separated.
  There are no globs, nothing is guessed to be a secret from its name and there is no "everything
  except" list. An empty, invalid or duplicated list fails on every run, and so does a list without
  `promote-settings: true`. An approved key that is missing from `develop` fails the promotion, so a
  typo can't pass silently.
- **Add-only**: a key is added only when production doesn't have it. Existing production values are
  never changed, including existing empty strings, which count as existing settings.
- **Refused, all-or-nothing**: an approved key whose `develop` value is empty and would be added, or
  is a Key Vault reference (it would point production at `develop`'s vault), stops the whole
  promotion. So does a `DEVELOPMENT_`-prefixed key: the shared action never sends dev-only settings
  to production, so listing one fails loudly instead of being skipped. The allowlist approves
  non-secret keys; this safeguard only refuses known dev-only ones and doesn't classify anything
  else. Every input, environment and per-key check runs before the single write, so a refusal
  changes nothing.
- **Failed writes**: if the write itself fails or times out, Azure may or may not have applied it.
  Check production's settings before re-running; a re-run only adds keys that are still missing.
- **Output**: only setting names and counts are logged, never values.
- **Access**: the `production` GitHub environment's identity reads `develop` and writes production
  with the same Contributor role on the Static Web App described under Azure setup.

**Make this workflow the only writer of production settings while it runs.** The Azure CLI has no
atomic add: `az staticwebapp appsettings set` reads all production settings and writes the complete
set back. "Add-only" therefore means the workflow only chooses keys that were absent when it read
production; it is not an atomic guarantee. A manual edit, secret rotation or other automation that
changes production settings between that read and write can be lost, or have a newly added key
overwritten. Pause manual changes and other automation during production deployments, and serialize
production deployments in the caller, for example:

```yaml
concurrency:
  group: swa-${{ github.ref == 'refs/heads/main' && 'production' || github.ref }}
  cancel-in-progress: false
```

## Azure setup (for the optional features)

1. Create a Microsoft Entra app registration (or user-assigned managed identity) for GitHub Actions.
2. Add federated credentials for your repository's **`production`** and **`preview`** GitHub
   environments (subject `repo:<owner>/<repo>:environment:production` and `...:environment:preview`).
   The workflows run their jobs in those environments, so the subject is stable for every branch.
3. Grant it access:
   - **Contributor** on the Static Web App (environments, settings, backends).
   - For storage CORS: permission to list the storage account keys (for example **Storage Account
     Contributor**).
   - For Standard Key Vault settings: **Key Vault Secrets User** on the preview Key Vault.
4. Add the `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID` secrets and pass the
   Static Web App's name and resource group.

## Inputs

These common inputs apply to both plan entry points. Path meanings differ between source and
artifact mode as described below; defaults preserve source-mode behavior.

| Input | Default | Description |
|---|---|---|
| `runs-on` | `ubuntu-latest` | Runner for every job: one label, or a JSON list such as `["self-hosted", "Linux"]`. Self-hosted runners must be Linux with Docker (the deploy step is a container action) and, for the Azure features, the Azure CLI and `jq` |
| `artifact-name` | `''` | Optional string: exact artifact name from the same caller workflow run, without surrounding whitespace; empty keeps source mode |
| `app-location` | `/` | Source app path, or deploy-ready frontend directory inside the artifact (`app` recommended; `/` or `.` selects its root) |
| `api-location` | | Source managed Functions path, or published API directory inside the artifact (`api` recommended; must contain `host.json`); empty disables the managed API |
| `output-location` | `dist` | Built output relative to `app-location` in source mode; ignored and forced empty in artifact mode |
| `production-branch` | `main` | Pushes to this branch deploy to production |
| `environment-marker-file` | | Environment JSON file: checkout-relative before a source build; artifact-root-relative inside the selected app/API output after download and before deployment |
| `skip-feature-pull-request-previews` | `true` | Don't create a second preview for pull requests from `feature/*` branches (they deploy on push) |
| `static-web-app-name`, `resource-group` | | Enable the Azure features |
| `preview-limit` | `0` | Maximum previews; `0` means the plan maximum |
| `preview-limit-policy` | `fail` | `fail` or `delete-oldest` |
| `protected-environments` | | Comma-separated previews `delete-oldest` never deletes |
| `storage-account` | | Storage account whose Blob CORS rules should allow previews |
| `cors-methods` | `PUT OPTIONS` | CORS methods for previews |
| `cors-allowed-headers` | `content-type,x-ms-blob-type` | CORS allowed headers |
| `cors-exposed-headers` | `etag,x-ms-request-id` | CORS exposed headers |
| `cors-max-age` | `300` | Preflight cache in seconds |
| `promote-settings` | `false` | On production deployments only, add missing approved settings from the `develop` environment to production (add-only; see [Promote develop settings to production](#promote-develop-settings-to-production)) |
| `promote-setting-keys` | | Exact names of the non-secret settings approved for promotion, one per line or comma-separated; required with `promote-settings` |

Standard only:

| Input | Description |
|---|---|
| `production-backend-resource-id` | API backend linked to production |
| `preview-backend-resource-id` | API backend linked to branch previews |
| `backend-region` | Backend region (required for Function Apps and App Service) |
| `preview-key-vault` | Key Vault holding plain values for preview settings |
| `preview-key-vault-settings` | Lines of `SETTING_NAME=secret-name` |

Secrets: `static-web-apps-token` (required), `azure-client-id`, `azure-tenant-id`,
`azure-subscription-id`. Outputs: `environment` (`production`/`preview`), `environment-name`, `url`.

## How it works

- **Production vs preview**: only a push to `production-branch` is production. The build receives
  `DEPLOY_ENVIRONMENT` and `VITE_DEPLOY_ENVIRONMENT` in source mode; prebuilt frontend bundles must
  receive their values during the caller's build. `environment-marker-file` lets server code know
  where it runs. App settings can't carry this, because Static Web Apps copies production settings
  into new previews.
- **Preview names**: branch previews use the branch name with non-alphanumerics removed, lowercase,
  16 characters, as Static Web Apps does. Pull request previews may be named after the pull request
  number; the workflow finds the deployed environment by hostname.
- **Preview limit**: checked before deploying a new preview. Redeploying an existing preview never
  deletes anything.
- **Storage CORS**: after each preview deploy the preview's origin is added, then origins matching
  `https://<app>-*` that don't belong to an existing environment are removed. Production and other
  origins are never touched. A closed pull request's origin is removed in the cleanup job.
- **Settings promotion**: only on a push to `production-branch`, and before that deployment, when
  `promote-settings` is true: approved keys that exist in `develop` but not in production are added
  to production. It is strict, one-way and add-only; see the section above. Nothing is copied from
  production, and previews never receive copied settings from this workflow.
- **Preview Key Vault settings (Standard)**: after each preview deploy, the mapped Key Vault
  secrets are set in that preview.
- **Cleanup**: on a merged pull request, the head branch's preview is deleted (after unlinking a
  Standard backend), then the pull request preview is closed.

Not handled here: password protection, custom domains, enterprise-grade edge and provisioning
resources. Configure those on the Static Web App resource.

## Upgrading from v1

v2 removes the production → preview settings copy, a breaking change:

- Remove `sync-settings` and `sync-exclude-keys` from callers. Once a caller pins v2, passing them is
  rejected as an invalid input. Previews no longer receive production settings from this workflow;
  Standard callers can set preview values from Key Vault with `preview-key-vault-settings`.
- Opt in to the new, opposite direction with `promote-settings` and `promote-setting-keys` (see
  above). It is off by default, so nothing is promoted until a caller approves specific keys.
- Callers pinned to a v1 commit SHA are unaffected until they update the pin.
- Also fixed in v2: `artifact-name` validation no longer depends on the runner's locale. In v1.0.0 a
  runner with a C/POSIX locale accepted names with leading or trailing Unicode whitespace, such as
  U+FEFF or U+2000, which `actions/download-artifact` trims, so the artifact it fetched could differ
  from the validated name; a name that trims to empty selects every artifact. v1.0.0 itself is
  unchanged.

## Built on

- [resolve-swa-environment-action](https://github.com/jamesconsultingllc/resolve-swa-environment-action)
- [manage-storage-cors-action](https://github.com/jamesconsultingllc/manage-storage-cors-action)
- [sync-swa-settings-action](https://github.com/jamesconsultingllc/sync-swa-settings-action)

## Development

`free.yml` and `standard.yml` are generated from `tools/generate-entrypoints.py`; edit that file and
run `python3 tools/generate-entrypoints.py`. Run these checks before merging; CI runs actionlint and
the unit tests, and fails if the generated files are out of date:

```bash
python3 tools/generate-entrypoints.py
git diff --exit-code -- .github/workflows/free.yml .github/workflows/standard.yml
actionlint
python3 -m unittest discover -s tests -v
```

### GitFlow branches and releases

This repository uses GitFlow: `main` contains released versions, and `develop` is the integration
and default branch. The workflows' default `production-branch` remains `main`.

- Start `feature/*` branches from `develop`; merge them back into `develop` after checks pass.
- Start `release/<version>` from `develop`. Make stabilization changes only on the release branch.
  After validation, merge it into `main` with `git merge --no-ff`, create an annotated `v<version>`
  tag on that release commit (`git tag -a "v<version>" -m "Release v<version>"`), and merge the release
  branch back into `develop`. Publish a GitHub Release at the validated tag.
- Start `hotfix/*` branches from `main`. Merge fixes into both `main` and `develop`, and into any
  active release branch that needs the fix.
- Preserve merge history; do not rewrite history.

The GitFlow command-line tool is optional; normal Git commands support this process. GitFlow
metadata is clone-local, so each new clone needs these settings if using tooling that reads them:

```bash
git config --local gitflow.branch.master main
git config --local gitflow.branch.develop develop
git config --local gitflow.prefix.feature feature/
git config --local gitflow.prefix.release release/
git config --local gitflow.prefix.hotfix hotfix/
git config --local gitflow.prefix.support support/
git config --local gitflow.prefix.versiontag v
```

These settings describe the branch convention; they do not create branches or change GitHub's
default branch.

## License

[MIT](LICENSE)
