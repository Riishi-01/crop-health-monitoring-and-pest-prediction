PY ?= .venv/bin/python
PIP ?= .venv/bin/pip
DISTRICT ?= warangal
WINDOW ?= 0

.DEFAULT_GOAL := help
.PHONY: help install acquire advisories geo index plan composite spatial classify labels features model fusion uav mechanism water goal budget test verify validate check-site publish all serve clean-dist

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## Create the venv and install the package
	python3 -m venv .venv
	$(PIP) install --quiet --upgrade pip
	$(PIP) install --quiet -e ".[dev]"

advisories: ## Scrape the CICR advisory corpus (network)
	$(PY) -m cotton_ews advisories

geo: ## Resolve the district AOIs (network, once)
	$(PY) -m cotton_ews geo

index: ## Build the satellite scene index (network)
	$(PY) -m cotton_ews index --district $(DISTRICT)

plan: ## Build the budget-aware batch plan (no network)
	$(PY) -m cotton_ews plan --district $(DISTRICT)

composite: ## Run the batch plan: read, mask, composite (network)
	$(PY) -m cotton_ews composite --district $(DISTRICT)

spatial: ## Indices, delineation, field polygons (offline)
	$(PY) -m cotton_ews spatial --district $(DISTRICT)

labels: ## Parse the advisory corpus: the rainfall tables and the pest labels
	$(PY) -m cotton_ews labels

features: ## Build the feature table (the label joined to the weather)
	$(PY) -m cotton_ews features

model: ## Train the per-pest above-ETL model and publish the risk panel
	$(PY) -m cotton_ews model

fusion: ## Build the fused field ranking (the district risk and the field residual)
	$(PY) -m cotton_ews fusion

uav: ## Build the UAV survey plan against the blanket survey
	$(PY) -m cotton_ews uav

mechanism: ## Build the mechanism series (the advisory's rainfall and the model's verdict)
	$(PY) -m cotton_ews mechanism

water: ## M-6: the water-variance removal (the candidate biotic residual)
	$(PY) -m cotton_ews water

spectral: ## M-7: the district spectral weekly table (NDVI/NDRE/NDMI per window)
	$(PY) -m cotton_ews spectral

pesticide: ## M-9: the pesticide recommendation table with per-acre doses
	$(PY) -m cotton_ews pesticide

classify: ## The per-pixel crop classification (offline)
	$(PY) -m cotton_ews classify --district $(DISTRICT)

acquire: advisories geo index ## Everything that needs the network

goal: ## Print the goal state, the budget and the task table
	$(PY) -m cotton_ews goal

budget: ## Print the byte ledger
	$(PY) -m cotton_ews budget

test: ## Run the test suite
	$(PY) -m pytest -q

verify: ## Verify a composite against an independent direct read
	$(PY) tools/verify_composite.py --district $(DISTRICT) --window $(WINDOW)

validate: ## Schema-validate every artefact
	$(PY) -m cotton_ews validate

check-site: ## The site's contracts: no CDN, the payload budget, the four states
	$(PY) tools/check_site.py

publish: ## data/curated -> site/data/*.js
	$(PY) -m cotton_ews publish

all: ## Everything offline against the cached raw layer
	$(PY) -m cotton_ews all

serve: ## Serve site/ at http://localhost:8000
	$(PY) -m http.server --directory site 8000

clean-dist: ## Remove the composites (keeps the ledger and the index)
	rm -rf data/raw/composite

spectral-model: ## M-8: the spectral pest model (does the canopy signature add signal?)
	$(PY) -m cotton_ews spectral-model

weather-weekly: ## M-10: weekly weather aggregates per advisory week (Warangal)
	$(PY) -m cotton_ews weather-weekly
