#!/bin/bash
# Start NFA Telemetry Stack (OTEL Collector + Prometheus + Alertmanager)
# Usage: ./start.sh [start|stop|restart|status|logs]

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

# Prefer compose v2 plugin ('docker compose'), fall back to legacy v1 binary
if docker compose version >/dev/null 2>&1; then
    COMPOSE="docker compose"
else
    COMPOSE="docker-compose"
fi

# Compose knows a stack by the name of its folder, and would take one of this server in another folder "telemetry" for its own
case "${1:-start}" in start|stop|restart)
    others=$(docker ps -a --filter label=com.docker.compose.project=telemetry --format '{{.Names}}' 2>/dev/null |
        grep -vxE 'nfa-(otel-collector|prometheus|alertmanager)' | paste -sd' ')
    if [ -n "$others" ]; then
        echo "Another stack of this server has the same name for Docker Compose, telemetry: $others" >&2
        echo "Give that one another name first, with COMPOSE_PROJECT_NAME in the file .env beside its Compose file." >&2
        exit 1
    fi
esac

case "${1:-start}" in
    start)
        echo "Starting NFA Telemetry Stack..."
        $COMPOSE up -d || exit $?
        echo ""
        echo "Services started:"
        echo "  - OTEL Collector: http://localhost:4317 (gRPC), http://localhost:4318 (HTTP)"
        echo "  - Prometheus:     http://localhost:9090"
        echo "  - Alertmanager:   http://localhost:9093"
        echo ""
        echo "To view logs: ./start.sh logs"
        ;;
    stop)
        echo "Stopping NFA Telemetry Stack..."
        $COMPOSE down
        ;;
    restart)
        echo "Restarting NFA Telemetry Stack..."
        $COMPOSE restart
        ;;
    status)
        $COMPOSE ps
        ;;
    logs)
        $COMPOSE logs -f --tail=100
        ;;
    *)
        echo "Usage: $0 [start|stop|restart|status|logs]"
        exit 1
        ;;
esac
