import logging


class RequestPathFilter(logging.Filter):
    """Keep the request method, path and status in runserver's access log."""

    def filter(self, record):
        if isinstance(record.args, tuple) and record.args and isinstance(record.args[0], str):
            method, space, rest = record.args[0].partition(" ")
            target, separator, version = rest.partition(" ")
            if space and "?" in target:
                line = method + " " + target.partition("?")[0] + separator + version
                record.args = (line, *record.args[1:])
        return True
