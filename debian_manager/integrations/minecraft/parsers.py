import re

PLAYER_LIST = re.compile(r"There are (\d+) of a max of \d+ players online:\s*(.*)", re.DOTALL)
