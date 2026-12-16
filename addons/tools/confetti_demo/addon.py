# confetti_demo : a button for the tools of Playout that plays a confetti animation, the model of an addon that adds a tool to a page


def register(
    host,
):  # called once by Elmuth at startup, the routes answer 404 while the addon is off
    @host.route("/addons/confetti_demo/button")
    def button():  # the fragment that {{ addon_slot('playout_tools') }} loads in the page
        return host.render("button.html", pieces=int(host.settings()["pieces"]))