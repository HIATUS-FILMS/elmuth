# sends a message to base.html, the response is swapped as usual

import json

from flask import make_response


def with_toast(body, message):
    response = make_response(body)
    response.headers["HX-Trigger"] = json.dumps({"toast": message})
    return response