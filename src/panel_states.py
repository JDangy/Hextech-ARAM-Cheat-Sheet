"""Loading and death share the real-data/demo-separated panel design."""
from panel_design import render


def render_loading(ev, scale=1.0):
    return render(ev, state="loading", scale=scale)


def render_death(ev, scale=1.0):
    return render(ev, state="death", scale=scale)
