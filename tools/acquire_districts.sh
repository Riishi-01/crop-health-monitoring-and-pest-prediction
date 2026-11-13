#!/bin/zsh
# The five-district acquisition (option C1): plan -> composite, both band phases,
# cheapest district first so completed districts accumulate if the run is interrupted.
#
# **STOPPED 2026-11-13 by the author's decision: the AOI is Warangal only.** The run
# charged 9.60 GiB (karimnagar complete, mahabubnagar phase 1 complete and part of
# phase 2) before it was killed, and the cap is now 22 GiB with ~1.4 GiB remaining, so
# re-running this script will be REFUSED by the byte budget — by design. It is kept
# because it documents exactly how the attempt was made; the partial composites stay
# on disk, untracked and unpublished.
#
# Resumable by construction: the batch state (data/raw/batch_state_<district>.json)
# records every completed window, and the byte ledger records every charge, so
# re-running this script continues where it stopped.
set -u
cd "$(dirname "$0")/.."
PY=.venv/bin/python
LOG=data/raw/acquire_five.log

for district in karimnagar mahabubnagar adilabad khammam wardha; do
  echo "=== $district phase 1 (red, nir, scl)  $(date -u +%FT%TZ)" | tee -a $LOG
  $PY -m cotton_ews plan --district=$district --phase=1    >> $LOG 2>&1
  $PY -m cotton_ews composite --district=$district --phase=1 >> $LOG 2>&1
  echo "=== $district phase 2 (rededge1, swir22)  $(date -u +%FT%TZ)" | tee -a $LOG
  $PY -m cotton_ews plan --district=$district --phase=2 --bands=rededge1,swir22 >> $LOG 2>&1
  $PY -m cotton_ews composite --district=$district --phase=2 >> $LOG 2>&1
  echo "=== $district done  $(date -u +%FT%TZ)" | tee -a $LOG
  $PY -m cotton_ews budget >> $LOG 2>&1
done
echo "=== all five districts acquired  $(date -u +%FT%TZ)" | tee -a $LOG
