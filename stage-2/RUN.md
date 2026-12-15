# Running Exposure Stage 2

## Build and Run from Clean Container

```bash
docker build -t exposure-stage-2 ./stage-2
docker run --rm -p 8080:8080 -e PORT=8080 exposure-stage-2
```

Once running, the service is accessible at `http://localhost:8080`.
