"""What holds for any ping, whether it is being read (`datasets`) or made into a feature (`features`)."""

from datetime import timedelta

# A ping that landed later than this says where the bus was, not where it is.
MAX_LAG = timedelta(minutes=10)
# The first feet of a pattern, where a bus waits at its terminal. Time there isn't slow driving.
TERMINAL_FT = 500
