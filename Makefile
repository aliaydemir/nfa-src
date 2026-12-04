# NFA test entrypoint. Test deps: pytest, pyyaml, requests, jinja2, ruamel.yaml
# (install them in whatever python3 environment is on PATH; no venv is assumed).
# The node test legs use the built-in node:test runner and require Node >= 18.

.PHONY: test test-ruamel-distro test-all lint

# The native install takes ruamel.yaml from the distribution (python3-ruamel.yaml: 0.17.16 on
# Ubuntu 22.04); a developer machine and the Docker image have a current release. The two differ
# where the inventory writers lean on ruamel (comment tokens, %YAML directives, how an emptied
# block is written), so a run on one says nothing about the other: on 1 Dec 2026 the first run on
# 0.17.16 found a host file written unparseable that every run on 0.19 had passed.
# test-ruamel-distro runs the Python tests against that release in a venv of its own, which sees
# the other packages of the python3 on PATH. The venv is created on first use (needs network
# access once) and is not tracked.
RUAMEL_DISTRO_VERSION ?= 0.17.16
RUAMEL_DISTRO_VENV ?= .venv-ruamel-distro

test:
	python3 -m pytest nfa/ -q
	node --test nfa/test_*.mjs
	@# bash -n sweep over every bash file, sourced ones without a shebang included.
	@# bin/ also holds python scripts: only a python shebang takes a file out.
	@for f in install.sh uninstall.sh nfa/*.sh html/*.sh bin/* docker/*.sh telemetry/*.sh presentation/*.sh \
			nfa/sw-base/*.sh nfa/sw-base/cmd nfa/sw-base/nvc nfa/sw-base/nvt \
			nfa/sw-base/bash.bashrc docker/dotf/bashrc docker/nfa-vrf docker/curl-vrf \
			docker/nfa-netagent-service; do \
		[ -f "$$f" ] || continue; \
		head -1 "$$f" | grep -q '^#!.*python' && continue; \
		bash -n "$$f" || { echo "bash -n failed: $$f"; exit 1; }; \
	done
	@echo "make test: all legs passed"

$(RUAMEL_DISTRO_VENV)/.ruamel-$(RUAMEL_DISTRO_VERSION):
	python3 -m venv --system-site-packages $(RUAMEL_DISTRO_VENV)
	$(RUAMEL_DISTRO_VENV)/bin/python -m pip install --quiet --no-deps --disable-pip-version-check \
		"ruamel.yaml==$(RUAMEL_DISTRO_VERSION)"
	@$(RUAMEL_DISTRO_VENV)/bin/python -c "import ruamel.yaml, sys; sys.exit(ruamel.yaml.__version__ != '$(RUAMEL_DISTRO_VERSION)')" \
		|| { echo "ruamel.yaml $(RUAMEL_DISTRO_VERSION) is not what $(RUAMEL_DISTRO_VENV) imports"; exit 1; }
	@touch $@

test-ruamel-distro: $(RUAMEL_DISTRO_VENV)/.ruamel-$(RUAMEL_DISTRO_VERSION)
	@# The venv first on PATH: the tests, and the CGIs some of them start, run its python3
	PATH="$(abspath $(RUAMEL_DISTRO_VENV))/bin:$$PATH" python3 -m pytest nfa/ -q
	@echo "make test-ruamel-distro: passed on ruamel.yaml $(RUAMEL_DISTRO_VERSION)"

# Before a change to the inventory writers or the YAML helpers is committed
test-all: test test-ruamel-distro

lint: test
