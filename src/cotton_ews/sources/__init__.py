"""STAGE 1 — acquisition.

    advisories.py   scrape the CICR index, download the PDFs, hash them
    geo.py          geoBoundaries -> district AOIs in EPSG:32644
    satellite.py    the Sentinel-2 scene index and the budget-aware batch reader
    weather.py      NASA POWER daily meteorology per location
"""
