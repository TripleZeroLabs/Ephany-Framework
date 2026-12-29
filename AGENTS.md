# AGENTS.md

Context for coding agents working in this repository. Humans may find it a
faster orientation than the README, which is written for people setting the
project up.

## What this is

A Django REST Framework backend for tracking a **standard kit of parts across a
portfolio of sites** — data centres, coworking floors, retail stores. Anywhere
the same catalog of assets is installed at many locations and someone needs to
know what is actually where.

It is API-only. There is no server-rendered UI beyond the Django admin.

## Getting oriented fast

```bash
pip install -r requirements.txt
cp .env.example .env          # set DJANGO_SECRET_KEY
python manage.py migrate
python manage.py seed_demo    # 15 sites, 20 assets, ~4000 instances
python manage.py runserver
```

Then read [`openapi.yaml`](openapi.yaml), or browse `/docs/`. The schema is
generated from the code and committed, so it is the authoritative description
of every endpoint — prefer it over reading serializers to work out response
shapes.

## Architecture

Four first-party apps, plus examples that are not part of the framework:

| App | Owns |
| --- | --- |
| `assets` | The catalog: what a thing *is*, independent of where it is installed |
| `projects` | The portfolio: sites, projects, snapshots, and installed instances |
| `access` | Authentication, API keys, workspaces and roles, permissions, deploy checks |
| `users` | User accounts and per-user unit preferences |
| `examples/` | Sample integrations and scripts. Nothing in the core depends on these. |

### The domain spine

```
Asset  (catalog definition, e.g. "42U Server Rack", type_id RK-4200)
  └── AssetComponent      assemblies: a rack ships with 2 PDUs and a fan tray

Prototype (a versioned standard, e.g. RTL-STD 2025.1 — what SHOULD be there)
  └── PrototypeItem       this asset, this many

Project (one site's fit-out)
  └── Snapshot            a point in time, declaring the Prototype it was built to
        └── AssetInstance one physical occurrence of a catalog Asset
              └── AssetComponentInstance   optional components actually included
```

Three things get confused with each other, so keep them apart. `Asset` is what
a thing is. `PrototypeItem` is what should be installed. `AssetInstance` is what
is installed. Drift is the gap between the last two.

Three endpoints work across that spine:

| Route | Answers |
| --- | --- |
| `GET /assets/{id}/summary/` | Where is this asset installed portfolio-wide, and what would replacing it cost? |
| `GET /snapshots/{id}/drift/` | How does this site differ from the standard it was built to? |
| `POST /projects/{id}/instantiate/` | Create a snapshot stamped from a standard. |

`assets/summary.py` aggregates across that spine: `GET /assets/{id}/summary/`
reports where one catalog asset is installed across the whole portfolio, with
replacement cost.

`Site` groups projects at the same physical location. An `AssetInstance` is one
unit — a row with `Quantity: 12` in a source spreadsheet becomes twelve
instances, because each can carry its own location, tag, and custom fields.

## Rules that are easy to break

These are enforced by tests. Breaking one usually fails CI rather than
misbehaving quietly, but knowing them saves a round trip.

**Regenerate the schema after touching any serializer, viewset, or route.**

```bash
python manage.py spectacular --file openapi.yaml --validate --fail-on-warn
```

`--fail-on-warn` is not optional politeness: it fails when an endpoint cannot be
described accurately, which is how the committed spec stays honest. CI checks
that `openapi.yaml` matches the code.

**Every paginated list must have a total order.** Model `Meta.ordering` must end
in a unique field, or pagination can repeat and skip rows while the count still
looks right. `assets/tests.py` walks the router and fails on any endpoint that
breaks this. Client-supplied `?ordering=` is handled by `StableOrderingFilter`
in `ephany_framework/filters.py`, which appends the primary key.

**`Asset.custom_fields` is validated against `AssetAttribute`.** Keys must be
defined there first, values must match the declared `data_type`, and choice
fields must use a defined `AssetAttributeChoice`. Adding an ad-hoc key raises
`ValidationError` in `Asset.clean()`.

**Unit conversion happens in the serializer layer**, not middleware — see
`UnitConverter` in `ephany_framework/utils.py`. Values are stored in base metric
(mm, kg, m²) and converted to the requesting user's preference on read and
write. Direct ORM writes bypass this, so seed and migrate in base metric. API
key requests have no user and therefore no preference: they read and write base
metric.

**Anything that aggregates across projects must pick one snapshot per project.**
A project holds several snapshots of the same physical installation, so summing
across all of them multiplies every unit by the snapshot count and returns a
wrong number in a correct-looking response. `assets/summary.py` takes the
newest per project and states that in `totals.basis`. `assets/test_summary.py`
pins it - that test is the only thing standing between this endpoint and a
plausible lie.

**A Prototype version is immutable once a snapshot references it.**
`PrototypeItem.clean()` refuses the edit. Changing a referenced version rewrites
history — a site that passed inspection becomes non-compliant because someone
edited a spec. Publish a new version instead; that is what the version field is
for. `Snapshot.prototype` is deliberately per-snapshot rather than per-project,
so a project can change standard between phases and its earlier phases stay
judged against what they actually claimed.

**Drift compares a snapshot against its own prototype**, never against the
newest revision of that standard. Measuring everything against the latest
revision turns the whole portfolio red the day someone publishes one, and a
report that is always red is one nobody opens. `projects/drift.py` holds the
comparison; `projects/test_drift.py` pins the rule.

**Meta option changes need a migration.** `makemigrations` produces an
`AlterModelOptions` with no schema change, but Django will complain about
missing migrations without it.

## Authentication

One layer. `access/authentication.py` establishes identity; a single permission
class in `access/permissions.py` decides access. Three credentials, all
composable:

| Credential | Header | For |
| --- | --- | --- |
| API key | `X-API-Key: <key>` | Machine clients: plugins, CLIs, sync jobs |
| Auth token | `Authorization: Token <token>` | User-scoped clients |
| Session | cookie | Browser: admin and browsable API |

`API_ALLOW_ANONYMOUS` defaults to `DEBUG`, so local development is open and a
deployment with `DEBUG=False` is closed. 401 means no credential was sent, 403
means one was sent and rejected — keep that distinction if you touch this code.

Do not reintroduce an auth check in middleware. Splitting the decision across
two layers is what caused three separate bugs; `access/tests.py` pins the full
credential matrix.

## Workspaces

A workspace is a boundary around data and the people who may touch it. A user
holds one `Membership` per workspace, each with a role:

| Role | May |
| --- | --- |
| Viewer | Read, and download attachments |
| Editor | Also create, change and delete content |
| Admin | Also add and remove members and change their roles |

Ask `membership.can_edit` and `membership.can_manage_members` rather than
comparing role names, so what a role means is defined in one place.

### Content belongs to a workspace

Every asset, manufacturer, category, attribute, file, vendor, prototype, site
and project has a non-null `workspace`. Nothing is shared: each workspace has
its own manufacturers, categories, attributes and vendors. Rows that hang off
one of those (snapshots, instances, prototype items, components, vendor
products, attribute choices) take their workspace from the parent rather than
storing their own, so the two can never disagree.

Each model says how to reach its workspace in a `WORKSPACE_PATH` class
attribute (`"workspace"`, or a lookup such as `"snapshot__project__workspace"`).
`access/scoping.py` reads it; nothing else should spell those paths out.

Content is served under `/workspaces/{workspace_slug}/<resource>/`. When you
add a content model or route:

- **Top-level model:** inherit `access.models.WorkspaceOwned`. A field that was
  globally unique becomes a `UniqueConstraint` with `workspace`. Wrap an ID
  people type in `Lower()`, as `Asset.type_id` and `Manufacturer.code` do, and
  look it up with `__iexact`.
  **Dependent model:** set `WORKSPACE_PATH`, and check in `clean()` that every
  other foreign key points into the same workspace
  (`scoping.require_same_workspace`).
- **Viewset:** `WorkspaceContentMixin` first in the bases, and
  `WorkspaceFilterBackend` in place of `DjangoFilterBackend`. Do not write a
  workspace filter by hand in `get_queryset`; for an extra query inside an
  action, use `self.scoped(queryset)`.
- **Serializer:** inherit `WorkspaceScopedSerializer`. It narrows every related
  field to the workspace, so an id from elsewhere is refused with the same
  "does not exist" as a missing one, and it turns a per-workspace uniqueness
  clash into a 400. A lookup you write by hand (an id inside a JSON list, a
  name inside `custom_fields`) is not covered: scope it with `self.workspace`
  and add a test to `CrossWorkspaceLinkTests`.
- **Route:** add it to `CONTENT_ROUTES` in `ephany_framework/urls.py`.
  `access/test_content.py` walks that list and fails until the new route has
  test data.
- **Commands** work through the ORM, where no URL supplies a workspace. Take
  `--workspace` (`access/commands.py`) and put it in every lookup. A name such
  as a `type_id` matches a row in each workspace that uses it.

The model field has no default on purpose: a row created without a workspace
should fail, not land quietly in Open Ephany.

### The `/api/` alias

The API is served at the root, and again under `/api/` for clients configured
before 0.4.0. Both come from `api_urlpatterns` in `ephany_framework/urls.py`, so
add a route there and it is served at both. The schema describes the root only.
Do not add a top-level route named `admin`, `api`, `media` or `static`.

### The old top-level routes

`/assets/`, `/projects/` and the rest still exist because the Revit
plugin and sync scripts call them. They are deprecated, read-only (a write is
a 405) and show Open Ephany only. Each is built from the real viewset by
`access.content.legacy()`, so there is one implementation. They can be removed
once no client calls them: delete the third column of `CONTENT_ROUTES`, the
`Legacy*` lines and `OldRouteTests`.

Rules that hold now:

- **Every user is in Open Ephany** (`slug` `open-ephany`), added by a signal in
  `access/signals.py` as a Viewer, or as Admin if created as a superuser.
  Nobody can leave it or be removed from it.
- **No superuser bypass in the API.** A superuser sees the workspaces they
  belong to, like anyone else. The Django admin is where they see everything.
- **A workspace you are not in is a 404**, the same as one that does not exist,
  so slugs cannot be discovered by trying them.
- **Only admins see the member list.** Everyone else sees their own membership.
  Open Ephany contains every user, so listing it would leak every account.
- **A workspace always has an admin.** The last one cannot be demoted or leave.
- **Slugs never change.** They are part of every URL under the workspace.
- **An API key may belong to one workspace** (`APIClient.workspace`). There it
  acts as an editor: content only, never members. A key with no workspace is
  refused on workspace routes and can only read the old top-level ones.
- **A viewer who writes gets a 403**, not a 404: they can already see the row.
- **No credential on a workspace route is a 401** even when
  `API_ALLOW_ANONYMOUS` is on. Anonymous access reaches the old routes only.

Routes under `/workspaces/{workspace_slug}/` use `IsWorkspaceMember`, which
resolves the workspace and leaves `view.workspace` and `view.membership` for
the view. `access/test_workspaces.py` and `access/test_content.py` pin all of
the above.

**Account creation is staff-only** (`users/views.py`), and a non-staff user
sees only their own account. Content is now scoped, so an account no longer
opens all data, but sign-up is still closed. Re-opening it means: letting
`POST /users/` through for anonymous callers with rate limiting, deciding
whether an address must be verified first, and accepting that every new account
can read Open Ephany.

## Commands

```bash
python manage.py test                    # full suite
python manage.py check                   # config sanity
python manage.py check --deploy          # pre-release checks, incl. access.W001
python manage.py seed_demo --flush       # reload demo data
python manage.py clear_demo --dry-run    # preview removing it
python manage.py clear_demo              # remove it, keeping your own records
python manage.py create_apikey "Name" --workspace <slug>   # mint an API key for a workspace
```

## Releases

The release number lives in `ephany_framework/version.py` (`VERSION`), not in
the tag. `GET /version/` and the schema's `info.version` both report it,
and the web app refuses to run against a server older than the one it needs.

- **Bump it when the API changes in a way a client could notice.** While the
  major number is 0, a breaking change (a route moved, a write refused, a
  field removed or renamed) bumps the middle number; anything else bumps the
  last. The web app's minimum (`MIN_API_VERSION` in Ephany-UI-React) must
  change with a breaking release, or it will run against servers it cannot
  use.
- **To release:** set `VERSION`, regenerate `openapi.yaml`, commit, then tag
  that commit `v<VERSION>` and push the tag. CI fails a tag that does not
  match `VERSION`.
- The response also carries the running commit, from git or `EPHANY_COMMIT`,
  so a server deployed between releases can be told apart from the release.

## Conventions

- New sample integrations go in `examples/`, as their own directory with a
  README. Do not add to the core apps.
- Scripts in `examples/api_scripts/` must not be named `test_*.py` — Django's
  test runner would try to collect them.
- List endpoints are paginated: `{count, next, previous, results}`. Detail
  endpoints return a bare object.
- The demo dataset lives in `projects/demo_data.py`, shared by `seed_demo` and
  `clear_demo`. Its teardown reference-counts shared lookups because
  `Asset.manufacturer` is CASCADE — deleting a demo manufacturer someone reused
  would take their assets with it. `projects/test_demo_data.py` pins that.
- Secrets come from the environment via `.env`. Never commit a real key, and
  never put one in a `VITE_*` variable in the frontend repo — those are inlined
  into the browser bundle.

## Related

- Frontend: [Ephany-UI-React](https://github.com/TripleZeroLabs/Ephany-UI-React)
- [BIM integration and units](docs/bim-integration.md)
- [Contributing](CONTRIBUTING.md)
