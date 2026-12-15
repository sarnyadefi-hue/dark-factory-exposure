# Running Exposure Stage 1

## Build and Run from Clean Container

```bash
docker build -t exposure-stage-1 ./stage-1
docker run --rm -p 8080:8080 -e PORT=8080 exposure-stage-1
```

Once running, the service is accessible at `http://localhost:8080`.
