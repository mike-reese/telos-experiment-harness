"""The observer: one local web page that reads the store and starts the harness command.

It holds no state of its own. The ledger comes from `experiments/` joined with the store, the
launch form from the catalogs of the two images, and the run view from the rows of the store.
It knows no form name and no measurement name. Each name comes from a catalog at run time.
"""
