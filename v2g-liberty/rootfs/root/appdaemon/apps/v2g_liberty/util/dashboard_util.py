"""Keep the graphs on a FlexMeasures asset page in step with the settings."""

PricePair = tuple[int, int]


def replace_price_sensors(
    sensors_to_show: list | None, old: PricePair, new: PricePair
) -> list | None:
    """Show the ``new`` price sensors where a dashboard shows the ``old`` ones.

    Both pairs are (consumption price sensor id, production price sensor id);
    the two are equal for a contract with one price. Without the old ones on
    the dashboard, a "Prices" graph is put on top, unless the new ones are
    there already. Everything else stays as it is, as users arrange their
    graphs by hand.

    A dashboard that is not set (None) or empty is returned unchanged:
    FlexMeasures picks the graphs itself, or the user chose to have none.

    :param sensors_to_show: as FlexMeasures stores it. A graph is a sensor id,
                            a list of ids, or a dict with "sensor", "sensors"
                            or "plots" (a list of such dicts).
    :return: the new value; the input is not changed.
    """
    if not sensors_to_show or old == new:
        return sensors_to_show

    replacements: dict[int, list[int]] = {}
    for old_id, new_id in zip(old, new):
        new_ids = replacements.setdefault(old_id, [])
        if new_id not in new_ids:
            new_ids.append(new_id)

    result = [_replace_in_graph(graph, replacements) for graph in sensors_to_show]
    if result != sensors_to_show:
        return result
    if set(new) <= _shown_sensor_ids(sensors_to_show):
        return sensors_to_show
    return [{"title": "Prices", "sensors": list(dict.fromkeys(new))}, *result]


def _replace_ids(ids: list[int], replacements: dict[int, list[int]]) -> list[int]:
    """Replace the ids in a group, without showing any of them twice."""
    if not any(i in replacements for i in ids):
        return ids
    return list(dict.fromkeys(n for i in ids for n in replacements.get(i, [i])))


def _replace_in_graph(graph, replacements: dict[int, list[int]]):
    """Replace the ids in one graph, in the notation the graph is written in."""
    if isinstance(graph, int):
        ids = _replace_ids([graph], replacements)
        return ids[0] if len(ids) == 1 else ids
    if isinstance(graph, list):
        return _replace_ids(graph, replacements)
    if not isinstance(graph, dict):
        return graph

    result = {}
    for key, value in graph.items():
        if key == "sensor":
            ids = _replace_ids([value], replacements)
            if len(ids) == 1:
                result["sensor"] = ids[0]
            else:
                result["sensors"] = ids
        elif key == "sensors":
            result["sensors"] = _replace_ids(value, replacements)
        elif key == "plots":
            result["plots"] = [_replace_in_graph(plot, replacements) for plot in value]
        else:
            result[key] = value
    return result


def _shown_sensor_ids(graphs: list) -> set[int]:
    """All sensor ids on a dashboard."""
    ids: set[int] = set()
    for graph in graphs:
        if isinstance(graph, int):
            ids.add(graph)
        elif isinstance(graph, list):
            ids.update(graph)
        elif isinstance(graph, dict):
            if "sensor" in graph:
                ids.add(graph["sensor"])
            ids.update(graph.get("sensors", []))
            ids |= _shown_sensor_ids(graph.get("plots", []))
    return ids
