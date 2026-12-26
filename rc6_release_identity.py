"""Provider-neutral immutable release coordinates, no runtime/network access."""
import os
import re

_SHA40 = re.compile(r"[0-9a-f]{40}\Z")


def release_coordinates():
    coordinates = [os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")]
    return coordinates if all(_SHA40.fullmatch(item) for item in coordinates) else None
