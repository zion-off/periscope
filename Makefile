PREFIX ?= $(HOME)/.local
BINDIR = $(PREFIX)/bin
MANDIR = $(PREFIX)/share/man/man1
PYTHON ?= python3

.PHONY: install uninstall test lint

install: ## Link the CLI and its man page into $(PREFIX)
	mkdir -p $(BINDIR) $(MANDIR)
	ln -sfn $(CURDIR)/bin/periscope $(BINDIR)/periscope
	ln -sfn $(CURDIR)/man/periscope.1 $(MANDIR)/periscope.1

uninstall: ## Remove the links that `make install` created
	rm -f $(BINDIR)/periscope $(MANDIR)/periscope.1

test: ## Run the unit tests
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) -m unittest discover -s tests

lint: ## Check that the script compiles and the man page is valid
	$(PYTHON) -c 'import ast, sys; ast.parse(open("bin/periscope").read())'
	@if command -v groff >/dev/null; then groff -man -ww -z man/periscope.1; \
	elif command -v mandoc >/dev/null; then mandoc -Tlint -Wwarning man/periscope.1; \
	else echo "skipping man page check: neither groff nor mandoc is installed"; fi
