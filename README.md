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
- **Settings sync**: copy production app settings into each preview, except excluded keys.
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

| Input | Default | Description |
|---|---|---|
| `runs-on` | `ubuntu-latest` | Runner for every job: one label, or a JSON list such as `["self-hosted", "Linux"]`. Self-hosted runners must be Linux with Docker (the deploy step is a container action) and, for the Azure features, the Azure CLI and `jq` |
| `app-location` | `/` | App source path |
| `api-location` | | Managed Functions API path |
| `output-location` | `dist` | Built output, relative to `app-location` |
| `production-branch` | `main` | Pushes to this branch deploy to production |
| `environment-marker-file` | | File written before the build with `{"environment":"production"\|"preview"}` |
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
| `sync-settings` | `false` | Copy production settings into each preview |
| `sync-exclude-keys` | | Comma-separated names or globs never copied |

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
  `DEPLOY_ENVIRONMENT` and `VITE_DEPLOY_ENVIRONMENT`, and `environment-marker-file` lets server code
  know where it runs. App settings can't carry this, because Static Web Apps copies production
  settings into new previews.
- **Preview names**: branch previews use the branch name with non-alphanumerics removed, lowercase,
  16 characters, as Static Web Apps does. Pull request previews may be named after the pull request
  number; the workflow finds the deployed environment by hostname.
- **Preview limit**: checked before deploying a new preview. Redeploying an existing preview never
  deletes anything.
- **Storage CORS**: after each preview deploy the preview's origin is added, then origins matching
  `https://<app>-*` that don't belong to an existing environment are removed. Production and other
  origins are never touched. A closed pull request's origin is removed in the cleanup job.
- **Settings sync**: production → preview with overwrite, skipping `sync-exclude-keys` and Key Vault
  references (which resolve only in production). Standard Key Vault settings are applied afterwards.
- **Cleanup**: on a merged pull request, the head branch's preview is deleted (after unlinking a
  Standard backend), then the pull request preview is closed.

Not handled here: password protection, custom domains, enterprise-grade edge and provisioning
resources. Configure those on the Static Web App resource.

## Built on

- [resolve-swa-environment-action](https://github.com/jamesconsultingllc/resolve-swa-environment-action)
- [manage-storage-cors-action](https://github.com/jamesconsultingllc/manage-storage-cors-action)
- [sync-swa-settings-action](https://github.com/jamesconsultingllc/sync-swa-settings-action)

## Development

`free.yml` and `standard.yml` are generated from `tools/generate-entrypoints.py`; edit that file and
run `python3 tools/generate-entrypoints.py`. CI runs actionlint and fails if the generated files are
out of date.

## License

[MIT](LICENSE)
