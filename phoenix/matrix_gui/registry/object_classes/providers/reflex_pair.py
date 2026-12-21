from .base_provider import ConnectionProvider


class ReflexPair(ConnectionProvider):
    def get_columns(self):
        return ["Label", "Local AI pairing", "Enabled", "Jobs", "Serial"]

    def get_row(self, data):
        return [data.get("label", ""), data.get("public", {}).get("pair", ""),
                "Yes" if data.get("enabled") is True else "No",
                ", ".join(sorted(data.get("routes", {}))), data.get("serial", "")]

    def get_default_channel_options(self):
        return []

    def get_conn_id(self, cid, data):
        return cid
