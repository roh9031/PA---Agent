# infra/docker

- `python.Dockerfile`: one image for the Python services (mock payer, nurse API, orchestrator
  worker, demo intake).
- `ui.Dockerfile`: the nurse review UI (Next.js production build).

Both are used by the `demo` profile in `docker-compose.yml`; see the README's "Run the demo with
Docker".
