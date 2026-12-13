QMLFORMAT ?= qmlformat
PYTHON ?= python3

.PHONY: install uninstall check lint test

install:
	./install.sh

uninstall:
	./uninstall.sh

check: lint test

lint:
	$(PYTHON) -m json.tool manifest.json >/dev/null
	@if command -v shellcheck >/dev/null 2>&1; then \
		shellcheck install.sh uninstall.sh; \
	else \
		echo 'SKIP: shellcheck not found'; \
	fi
	@if command -v "$(QMLFORMAT)" >/dev/null 2>&1; then \
		"$(QMLFORMAT)" PrimaryMirror.qml >/dev/null && echo 'PASS: QML parses'; \
	else \
		echo 'SKIP: Qt 6 qmlformat not found'; \
	fi

test:
	$(PYTHON) -m unittest discover -s tests -p "test_*.py" -v
