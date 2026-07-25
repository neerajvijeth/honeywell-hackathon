#!/usr/bin/env bash
# Start the EnergyPlus co-simulation MCP server in the container.
# The AEGIS backend (PHYSICS_MODE=energyplus) connects to it at
# http://localhost:8765/mcp for the live closed loop.
set -euo pipefail

BACKEND_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="energyplus-mcp-dev"
NAME="aegis-cosim"
PORT="${COSIM_PORT:-8765}"

if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "Docker image '$IMAGE' not found. Build it once with:"
  echo "  cd $BACKEND_DIR/vendor/EnergyPlus-MCP && docker build -t $IMAGE -f .devcontainer/Dockerfile .devcontainer"
  exit 1
fi

docker rm -f "$NAME" >/dev/null 2>&1 || true

echo "Starting EnergyPlus co-sim MCP server ($NAME) on port $PORT ..."
docker run -d --name "$NAME" -p "$PORT:8765" \
  -v "$BACKEND_DIR:/workspace_aegis" \
  -w /workspace_aegis/vendor/EnergyPlus-MCP/energyplus-mcp-server \
  "$IMAGE" \
  uv run python /workspace_aegis/energyplus_cosim/cosim_server.py

echo -n "Waiting for co-sim server health"
for _ in $(seq 1 30); do
  if curl -sf --max-time 2 "http://localhost:$PORT/health" >/dev/null 2>&1; then
    echo " — UP"; echo "Co-sim MCP server ready at http://localhost:$PORT/mcp"
    exit 0
  fi
  echo -n "."; sleep 2
done
echo " — TIMED OUT"; docker logs "$NAME" 2>&1 | tail -20; exit 1
