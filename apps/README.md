# Applications

## Migrated: OpenBao, Redis, and the GitHub Actions runner

`apps/openbao/` and `apps/redis/` are migrated from the sibling repo
`bento-kubernetes-deployments` (which deployed them imperatively via `kubectl apply` /
`helm install`). Both deploy into the `bento-dev` namespace, matching where they ran
before so Bento's existing connection config (service DNS names, port-forwards) still
works unchanged.

- **OpenBao** — Flux `HelmRepository` + `HelmRelease` (chart `openbao/openbao`), 3-replica
  Raft HA, same minimal dev-cluster resource limits as the source `values.yaml`. Initial
  init/unseal is a manual one-time step — see `apps/openbao/scripts/README.md` and
  `docs/secrets.md`.
- **Redis** — direct port of the source `redis-deployment.yaml` (same image, command,
  resource limits), with the PVC switched to KIND's default `standard` StorageClass
  instead of the source's hardcoded hostPath PV, and the password moved out of git into a
  manually-created Secret (see `docs/secrets.md`).
- **GitHub Actions runner** (`apps/github-runners/`) — migrated from a separate `github_runners`
  GitRepository source into plain manifests in this repo, same pattern as Redis. That sibling
  repo now only holds the Docker image build (Dockerfile, `deploy.sh`); this repo owns the
  Deployment/ConfigMap/ServiceAccount/RBAC and the `github-runners` namespace's ResourceQuota.
  The `GITHUB_TOKEN` Secret is manual — see `docs/secrets.md`.

## Bentra MCP (removed 2026-12-20)

No longer runs in the cluster. For local testing, run it from a `bentra-mcp` checkout with
`scripts/run-local.sh` (`http://localhost:8001/mcp` against Bento on `localhost:8000`).

## Firefly III (`apps/firefly/`)

Personal finance manager in its own `firefly` namespace. Data lives in the `firefly` database
(role `firefly`) on the NAS Postgres (`192.168.0.183:5433`), which Bentra dev also uses: skip
it when cleaning up test databases. Attachments are on the `firefly-upload` PVC, which does
not survive a cluster recreate. A daily CronJob runs Firefly's recurring tasks.

There is no ingress. Port-forward it and open <http://firefly.localhost:8085>:

```bash
kubectl --context kind-desktop -n firefly port-forward svc/firefly 8085:8080
```

To upgrade, bump the image tag in `deployment.yaml`; migrations run on start, so back up the
database first. The Secret is manual, see `docs/secrets.md`.

The `firefly-backup` CronJob dumps the database every Sunday at 04:00 to the `firefly-backup`
PVC and keeps the newest 12. The PVC does not survive a cluster recreate, and attachments are
not included. To take a dump now:

```bash
kubectl -n firefly create job --from=cronjob/firefly-backup firefly-backup-manual
```

A launchd job copies the dumps to the MacBook, so one survives losing both the NAS and the mini.
That copy, restoring a dump and the Finance bot's monthly transaction import are described in
[docs/firefly-import.md](../docs/firefly-import.md).

## Terraform state (`apps/tfstate/`)

Namespace `tfstate` holds the Terraform state of `databricks-unity-catalog-terraform`
(kubernetes backend: one Secret `tfstate-default-<key>` per requested resource, plus a
Lease per state for locking). Bentra runners authenticate as the `terraform-state`
ServiceAccount, whose Role covers Secrets and Leases in this namespace only. The
namespace's quota allows no pods. Token setup: `docs/secrets.md`.

## Capacitor (Flux UI)

Not deployed in-cluster. Run Capacitor Next locally instead — it uses your kubeconfig and adds
nothing to the cluster:

```bash
brew tap gimlet-io/capacitor && brew install capacitor
capacitor --port 3333   # open http://localhost:3333
```

The legacy in-cluster Capacitor (`ghcr.io/gimlet-io/capacitor-manifests`, final release
`v0.4.8`) was tried and removed: it queries Flux beta APIs that Flux 2.9 no longer serves, so it
shows no events.

## Not migrated

- **Postgres** — already runs outside `bento-kubernetes-deployments`, as a standalone
  container on the NAS. Not part of this repo.

## Future work

A self-host Helm chart packaging Bento + its backing services for external end users has
been discussed as a separate, later effort — it would live in `bentra-runners` (alongside
the existing `charts/bentra-runner` chart), not here. This repo's `apps/` directory is
Flux/GitOps for *this* cluster specifically, not a redistributable installer.

See `docs/adding-an-app.md` for the general how-to guide when onboarding further apps.
