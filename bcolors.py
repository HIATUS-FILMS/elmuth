# This is for command prompt colors

import datetime

# Source - https://stackoverflow.com/a/287944
# Posted by joeld, modified by community. See post 'Timeline' for change history
# Retrieved 2026-09-21, License - CC BY-SA 4.0


class bcolors:
    HEADER = "\033[95m"
    OKBLUE = "\033[94m"
    OKCYAN = "\033[96m"
    OKGREEN = "\033[92m"
    WARNING = "\033[93m"
    FAIL = "\033[91m"
    ENDC = "\033[0m"
    BOLD = "\033[1m"
    UNDERLINE = "\033[4m"


def console_log(
    level, message
):  # prints "HH:MM:SS [LEVEL] message", level is INFO, WARN or ERROR
    colors = {"INFO": bcolors.OKGREEN, "WARN": bcolors.WARNING, "ERROR": bcolors.FAIL}
    print(
        colors[level]
        + datetime.datetime.now().strftime("%H:%M:%S")
        + f" [{level}] "
        + message
        + bcolors.ENDC
    )


def bcol():
    pass