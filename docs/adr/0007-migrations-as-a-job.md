# 7. Database Migrations Run as a Separate Job

**Status:** Accepted (stage 14)

## Context

Locally the API container runs `alembic upgrade head` before starting. With 3 API pods in Kubernetes, three pods would try to migrate at the same moment, and a slow migration would make the pods fail their health checks.

## Decision

- In Kubernetes, migrations run once per release in `deploy/k8s/migrate-job.yaml`, before the new pods roll out.
- The API Deployment overrides the container command to start uvicorn only.
- Migrations must stay backwards-compatible for one release (add columns first, remove them a release later), because old and new pods run side by side during a rolling update.

## Consequences

- One extra step in every release (it belongs in the CD pipeline).
- Docker Compose keeps the simple "migrate on start" behaviour for local runs.
