import hashlib, time, uuid
from copy import deepcopy
from .reflex_pairs import bind_reflex_pairs
from .exceptions.manual_constraint_failure import ManualConstraintFailure

class DirectiveCompiler:
    def __init__(self, ir_map, root_gid):
        self.ir = ir_map
        self.root = root_gid

    def compile(self):
        root = self._build_public_tree(self.root)
        if any(ir.name == "directory_reflex" for ir in self.ir.values()):
            bind_reflex_pairs(root)
        return {"agents": root}

    # Commander Edition — editor-driven directive builder
    def _build_public_tree(self, gid):
        agent_ir = self.ir[gid]
        base_cfg = deepcopy(agent_ir.node.get("config", {}))

        node = {
            "universal_id": agent_ir.universal_id,
            "name": agent_ir.name,
            "serial": agent_ir.node.get("serial"),
            "config": base_cfg,
            "children": []
        }

        node["config"].setdefault("security", {})

        if agent_ir.name == "directory_reflex":
            pair = agent_ir.resolved.get("reflex_pair")
            if not pair or not pair.serial or pair.is_deployment_only():
                raise ManualConstraintFailure("Assign a Registry reflex_pair to Directory Reflex.")
            node["config"]["security"].pop("reflex_pair", None)
        elif "reflex_pair" in agent_ir.resolved:
            raise ManualConstraintFailure("Only Directory Reflex can accept a reflex_pair.")

        # inject editor public data
        for cname, con in agent_ir.resolved.items():
            if con.is_deployment_only():
                continue
            editor = getattr(con, "handler", None)
            if not editor:
                continue

            # --- autogen editors: strip private keys ---
            public_fields = editor.directive_fields()
            fields = deepcopy(public_fields if public_fields else con.fields)

            path = editor.get_directory_path()
            if path:
                # drop redundant "config" root if present
                if path[0] == "config":
                    path = path[1:]

                # if path is empty after trimming, write directly under config
                if not path:
                    node["config"].update(fields)
                else:
                    self._set_nested(node["config"], path, fields)

            else:
                node["config"].update(fields)

        # Only compiled Registry grants may supply callers, even after removing a bridge.
        if agent_ir.name in ("system_health", "alert_recorder"):
            node["config"].pop("reflex_callers", None)

        # recurse into children
        for child_gid in agent_ir.children:
            node["children"].append(self._build_public_tree(child_gid))

        return node

    def _set_nested(self, base: dict, path_parts: list[str], value):
        """Simple nested setter (replacement for AutoGenConstraint.set_nested)."""
        node = base
        for part in path_parts[:-1]:
            node = node.setdefault(part, {})
        node[path_parts[-1]] = value

    def _sanitize_public(self, data, category=None):
        """
        Commander Edition — lightweight sanitizer.
        Strips accidental secrets (passphrases, remote_privkey, etc.)
        but respects explicit editor directive_fields() outputs.
        """
        if not isinstance(data, dict):
            return data

        clean = {}
        for k, v in data.items():
            key_lower = k.lower()

            # keep explicit privkey fields — editor has allowed them
            if key_lower == "privkey":
                clean[k] = v
                continue

            # remove other sensitive tokens
            if "remote_priv" in key_lower or "pass" in key_lower:
                continue

            clean[k] = self._sanitize_public(v) if isinstance(v, dict) else v

        return clean
