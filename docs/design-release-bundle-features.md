# Release bundle optional features

## Decision

AONEXIS's normal installation path for self-hosted add-ons is a generic
`release-bundle` Optional Feature provider. Source checkout and local builds are
developer-only fallbacks and are not invoked by Settings.

The server accepts only a catalog feature ID. Download URLs, repositories,
versions, commands, hashes, and filesystem destinations are never API inputs.
They are derived from the source-controlled trusted catalog and bounded release
metadata.

Generally available entries pin the artifact SHA-256 in the reviewed catalog.
Publishing a new release does not silently authorize its installation: updating
the catalog digest is the review step that admits that exact artifact. Preview
entries may temporarily rely on the adjacent checksum asset, and are labeled as
such in Settings.

## Release admission checklist

Every generally available bundle update must complete all of the following. A
published release alone is not an update and must not be described as one.

1. Download the published artifact independently from the release page, rather
   than trusting the local packaging output.
2. Match its SHA-256 against the release asset digest and adjacent checksum
   asset.
3. Update the source-controlled `trusted-catalog.json` SHA-256 to that exact
   digest in a reviewed AONEXIS PR. Never carry the previous release's pin
   forward.
4. Run the provider's package-manifest, Add-on-manifest, smoke, atomic switch,
   service-health, and rollback-retention checks through the normal feature
   operation.
5. Record the admitted version, digest, byte size, job result, selected
   `current` target, retained rollback version, and preserved persistent-data
   measurements in `docs/implementation-status.md`.

The operator CLI derives valid feature IDs from the same trusted registry as
Settings and the API. Shell entrypoints must not maintain a second fixed
feature allowlist; catalog review remains the authorization boundary.

## Private Add-ons (2026-12-23)

A private Add-on is offered only on a machine whose `gh` holds the owner's
GitHub account. Without it the feature list omits the entry and the install
endpoint answers 404. This repository is public, so it never names one.

- `features/private_catalog.py` looks through the owner's private repositories
  for the topic `aonexis-addon` and reads `aonexis-catalog.json` from the default
  branch. The login is checked on every listing, the catalog every ten minutes.
  Anything doubtful stays hidden.
- The file holds `id`, `name`, `summary`, `artifact_name`,
  `allowed_host_capabilities` and `publisher_keys`. Size and time limits belong
  to the Host. A public catalog ID cannot be replaced.
- `platforms` says which builds exist: `linux-x86_64`, `macos-arm64`. Without it the
  Add-on counts as Linux only. On a Mac an Add-on without `macos-arm64` keeps its
  reason text and is neither installed, updated nor started. The unit file is the
  same on both; `launchd_units.py` runs it on a Mac. A Host older than this rejects
  the key, so update every Host before a catalog uses it.
- `keep_running` (optional, default false) marks a resident that must not stay
  down. Only the catalog can set it; the bundle's own manifest cannot. A marked
  service is restarted after any exit (including exit 0) one second later with
  no start limit (systemd: `Restart=always`, `RestartSec=1`,
  `StartLimitIntervalSec=0`; launchd: `KeepAlive`, `ThrottleInterval` 1), is
  enabled so the OS starts it at login without waiting for the Host, and is left
  out of the daily automatic update (a person presses Update). Disabling it
  stops it and removes the login start; removing it does the same. A failed
  update brings the previous version back with the same strength. The mark is
  read whenever the service is written (install, update, or starting a stopped
  one): a mark added or removed later never touches a running service and takes
  effect at the next such write, while the daily update follows the catalog at
  once. The copy saved at install keeps the mark, so it works without `gh`. An
  unmarked entry writes the same unit as before. As with `platforms`, a Host
  older than this rejects the key, so update every Host before a catalog uses it.
  One function (`release_bundle.settle`) brings a marked service to its wanted
  state, and every operation (install, update, roll back, enable, disable,
  remove, restore at boot) calls it last under a per-feature lock that holds
  across threads and processes: enabled on this machine means running strong
  and registered for login; disabled means stopped and not registered. While
  it is disabled it is never started: a first install, an update or a roll back
  runs the smoke test and swaps the version only, and the health check happens
  the next time it is enabled (the card says that this version has not been run
  yet). "Disabled" is only said when the Add-on registry state could be read
  and says so (or has no entry); if the state cannot be read, the service is
  neither stopped, unregistered nor started, updates and enabling are refused,
  and the card asks for attention, while a person pressing Disable still stops
  it; disabling or removing it from the extension list or
  from the Add-on's own page stops it too (an Add-on borrowed from another
  machine never stops this machine's service); a disable during an update waits
  and is not undone; and the restore at boot stops one that is disabled but
  still running or registered, registers one that is enabled but missing from
  the login start, and only flags a running version that differs from the
  selected one (read from the running process or the unit the OS has loaded,
  never from a record kept by the Host). A second install or update of the same
  feature is refused at once while one is in progress.
  Whether it is enabled comes from one read of the registry state file
  (`addons/registry.py::local_enabled`), not from the Add-on folder or its
  manifest: a missing folder, an entry of the wrong type, or a state file that
  is gone while a strong service still runs or a login start is still
  registered all count as "cannot tell", never as disabled. Disable succeeds
  only when "disabled" was written (or the entry is known to be gone);
  otherwise the service is stopped and the failure says that the registry
  still says enabled, so the restore will start it again once it is repaired.
  If a version that was installed while disabled does not become healthy when
  it is enabled, the Host stops it and goes back to the last version that did
  run (`verified-version`, which the version clean-up never deletes), leaving
  it disabled. A roll back after a failed update waits for the previous
  version to answer and says so when it does not.
  **Before rolling the Host back to a version that does not know the mark,
  disable every marked Add-on** (the older Host neither stops it on disable nor
  removes its login start). **Disable it as well before moving the data
  directory** (the login start points into the old location and would keep
  trying to start there every second).
- Release files are read through `gh`, then pass the same signature, downgrade,
  extraction and rollback checks as public bundles. The publisher key comes from
  the same private repository, so the trust anchor is the owner's account.
- An installed private Add-on stays listed after a logout so it can be disabled
  or removed. Updating it needs the login again.

## Trust and format

Each catalog entry fixes the GitHub owner/repository, release metadata endpoint,
artifact prefix, package manifest name, maximum download and expanded sizes,
and retained rollback version count. Redirects must remain HTTPS and on an
allowlisted host. Release metadata must contain an artifact for the normalized
`linux-x86_64` platform and an adjacent SHA-256 asset.

The tar archive has one top-level directory and no symlinks, hardlinks, devices,
absolute paths, `..` components, setuid/setgid bits, or files outside its root.
Its `control-deck-feature.json` is schema v1 and binds:

- feature ID, version, platform, architecture;
- one relative executable entrypoint;
- one relative Add-on v2 manifest;
- optional bounded provisioning arguments for that same verified entrypoint;
- a loopback health URL and bounded smoke arguments.

The package manifest cannot provide environment variables, arbitrary executable
paths beyond its single entrypoint, service names, working directories, shell
fragments, or host paths. Provisioning is an array-argument invocation of the
verified entrypoint, with a catalog-bounded timeout and the same provider-owned
persistent data/cache environment as the service. The provider builds the
systemd unit itself and supplies the managed version directory and fixed
AONEXIS integration environment. Provisioning and smoke inherit only a
small OS environment allowlist; AONEXIS service tokens and unrelated host
secrets are not forwarded. Their output is not captured into host memory or
returned through the API, and start/timeout failures are normalized as provider
errors.

## Transaction

Install/update uses this order:

1. fetch bounded release metadata and choose the catalog-bound platform asset;
2. download to `features/<id>/downloads/*.partial` and verify SHA-256;
3. safely extract into a sibling staging directory and validate both manifests;
4. run the entrypoint's optional bounded provisioning operation, then its smoke
   operation;
5. atomically rename staging to `versions/<version>` (or retain an already
   selected version's immutable files while repairing service/registry state);
6. atomically replace `current` with a relative symlink to that version;
7. generate and start a ControlDeck-owned user service, then poll loopback health;
8. install/update the Add-on v2 manifest in the Host registry.

Before step 6, failure leaves `current` unchanged. After step 6, service or
health failure switches `current` back to the previous target, restores the old
unit/Add-on manifest, and restarts it. A new version remains side-by-side only
when it passed package validation and smoke; it is not selected after rollback.
Successful updates retain the previous version for rollback and prune only
older provider-managed versions beyond the catalog retention count.

Provisioning may populate provider-owned feature data and shared caches before
the atomic switch. Those locations are intentionally persistent and are not a
version selection signal; a failed provision never changes `current`.

## Removal and ownership

### Services run outside the Host

An Add-on that runs as its own service and is only registered with the Add-on
registry has no `current` directory. The Feature list reports it as installed
(`managed: false`, `outside: <addon id>`) from the registry record and its last
health observation. Install, enable, disable, update and uninstall are refused
there, because they would place a second copy on the same port or drop the
owner's registration; the Extensions screen manages it. A broken `current` link
still belongs to the Host and can be repaired by reinstalling.

### Boot restoration

The Host restores installed, enabled release-bundle services once during startup,
in a worker thread. The auto-started Host already waits for its data mount. This
avoids starting Add-ons before their installed bundle and persistent data are
available. The Add-on registry's persisted `enabled` flag is authoritative; a
stale Feature flag must not re-enable an opted-out Add-on. Restoration never
changes capability grants or downloads/provisions/reinstalls a package.

For a stopped or missing unit, validate the selected installed package, recreate
the owned unit and start it, then check health. Running services are left running.
Failure is logged per feature and does not prevent other services or the Host from
starting. The normal Feature enable action uses the same recovery path, so a
stopped service is not reported as an invalid installation. An already enabled
Add-on retains its existing grants when the user requests recovery.

Add-on units remain managed through the Host's startup pass rather than independent
`systemctl enable` entries. Restarting the Host does not restart healthy Add-ons.
Machine boot is covered by `control-deck-web.service` being enabled, as established
by `./deck.sh service`.

### Removal

Removal stops and deletes only the provider-owned service, disables/uninstalls
the registered Add-on, removes `current`, then removes the provider-owned
`versions` and `downloads` trees. It does not remove Media Forge data, assets,
models, shared caches, or any directory outside
`<data_dir>/features/<id>`.

## Rejected alternatives

- Git clone/source build: mutable toolchains, excessive disk use, and
  non-reproducible install latency make it unsuitable as the default path.
- Caller-provided URL/repository/command: turns a Settings API into a remote code
  execution primitive and makes catalog review meaningless.
- In-place update: a failed extraction or health check destroys the known-good
  install and cannot provide atomic rollback.
- SHA supplied only by release metadata: compromise of that metadata can replace
  both artifact and hash. The first production catalog revision must pin a
  release signing identity or immutable digest in the catalog before the feature
  is marked generally available; until then it remains an explicit preview.
