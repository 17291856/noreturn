# The programs that go into the machine. They are static, so any Linux image takes them.
go = CGO_ENABLED=0 GOOS=linux go build -trimpath -ldflags='-s -w'

all: build/nr-agent build/redis-tool

build/nr-agent: $(wildcard agent/*.go) agent/go.mod
	cd agent && $(go) -o ../$@ .

build/redis-tool: $(wildcard demos/redis-sentinel/tool/*.go)
	cd demos/redis-sentinel/tool && $(go) -o ../../../$@ .

check:
	cd agent && gofmt -l . && go vet . && go test .
	python -m pytest -q
	ruff check . && ruff format --check . && mypy

clean:
	rm -f build/nr-agent build/redis-tool

.PHONY: all check clean
