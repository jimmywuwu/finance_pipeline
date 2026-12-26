.PHONY: venv test artifact
venv:
	python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt pytest
test:
	.venv/bin/python -m pytest -q tests
# dist/fp.pyz: a zipapp the dataplatform python-batch engine runs as `python fp.pyz <args>`.
# BUILD = hash of the package sources, recorded as code_version in every manifest line.
artifact:
	rm -rf build dist && mkdir -p build dist
	cp -r fp build/fp && find build -name __pycache__ -prune -exec rm -rf {} +
	echo "BUILD = \"$$(find fp -name '*.py' ! -name _build.py | sort | xargs cat | sha256sum | cut -c1-12)\"" > build/fp/_build.py
	printf 'import sys\nfrom fp.__main__ import main\nsys.exit(main())\n' > build/__main__.py
	python3 -m zipapp build -o dist/fp.pyz
	@echo built dist/fp.pyz
