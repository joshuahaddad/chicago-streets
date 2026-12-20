"""Scoring arrival predictions against the `arrivals` labels (#54).

Every predictor, CTA's own predictions first, puts its rows into one temporary table (`predictions`), and
one query scores them all (`metrics`), so a trained model and the schedule baseline go through the code
CTA's benchmark does. Postgres does the work: CTA makes about 11 million predictions a day.
"""
