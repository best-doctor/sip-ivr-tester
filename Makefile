PYTHON ?= pdm run python

.PHONY: check install test probe

check: test
	pdm lock --check

install:
	pdm install --check -d -G test

test:
	$(PYTHON) -m pytest -q

probe:
	pdm run probe $(ARGS)
