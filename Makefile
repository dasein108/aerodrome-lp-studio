.PHONY: install dashboard test lint
install:; pip install -e ".[dev]"
dashboard:; streamlit run src/aero_dashboard/app.py
test:; pytest -q
lint:; ruff check src
