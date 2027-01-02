#!/bin/bash
# Fabric Configuration API
# Backend for fabric-config.html

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

# Auth guard. Most actions are admin-only; a few read-only ones (used by sidebar
# and operator-visible pages) are open to any authenticated user.
source "$(dirname "$0")/auth-guard.sh"
NFA_CONFIG_WRITE_HELPER="${NFA_CONFIG_WRITE_HELPER:-$(dirname "$0")/nfa_config_write.py}"
export NFA_CONFIG_WRITE_HELPER
# Shared perm-floor helper for the inventory YAML writers in the python
# heredocs below: mkstemp defaults to 0600; preserve the target's mode with a
# 0644 read floor so git/backup/ansible sweeps keep read access (same fix as
# the plan/pattern JSON writers).
# The _nfa_yaml11_* helpers ride in the same variable because every writer
# heredoc expands it: each writer calls _nfa_yaml11_guard on its ruamel
# instance before the first load.
NFA_MODE_FLOOR_DEF='def _nfa_mode_floor(_ffd, _fdst):
    # mkstemp defaults to 0600; keep inventory readable for git/backup sweeps
    import os as _fos
    _fmode = ((_fos.stat(_fdst).st_mode & 0o777) if _fos.path.exists(_fdst) else 0o664) | 0o644
    _fos.fchmod(_ffd, _fmode)

def _nfa_yaml11():
    # nfa/fabric_transactions.py holds the rules the helpers below apply
    import os as _gos
    import sys as _gsys
    _gsys.path.insert(0, _gos.environ.get("NFA_DIR", ""))
    try:
        import fabric_transactions as _gtx
    except ModuleNotFoundError:
        from nfa import fabric_transactions as _gtx
    return _gtx

def _nfa_yaml11_guard(_yaml):
    # ruamel writes yes/no/on/off and base-60 forms (12:30:45, an all-decimal
    # MAC) unquoted, and Ansible, NVUE and PyYAML read those as booleans and
    # numbers. A string of that kind which the request adds is written quoted
    # as a value and refused as a new mapping key; scalars already in a file
    # are written back as they are.
    _nfa_yaml11().yaml11_guard(_yaml)

def _nfa_yaml11_truth(_value):
    # bool(_value) as Ansible reads a scalar this loader returned: a plain
    # yes/no/on/off is a boolean there and text here
    return _nfa_yaml11().yaml11_truth(_value)

def _nfa_yaml11_name_error(_name):
    # Error text for a name the role renders as an unquoted mapping key (VRF,
    # bond, interface, peer group, BGP neighbor) that a YAML reader takes for
    # something else than text, else None. Quoting it in the inventory does
    # not help there, so true, null or 123 are refused like yes/no/on/off.
    return _nfa_yaml11().yaml11_name_error(_name)

def _nfa_yaml11_address_error(_address):
    # The same for an address the role renders as an unquoted mapping key
    return _nfa_yaml11().yaml11_address_error(_address)

def _nfa_yaml11_peer_groups_error(_groups, _stored=None):
    # The same for the peer groups of a BGP profile request: the name of a
    # group and every neighbor (an interface or an address) that the stored
    # profile does not hold yet. What it holds stays as it is.
    for _pg, _val in (_groups.items() if hasattr(_groups, "items") else ()):
        _old = _stored.get(_pg) if hasattr(_stored, "get") else None
        _old_peers = _old.get("peers") if hasattr(_old, "get") else None
        _peers = _val.get("peers") if hasattr(_val, "get") else None
        _new = [_peer for _peer in (_peers if isinstance(_peers, (dict, list)) else ())
                if not isinstance(_old_peers, (dict, list)) or _peer not in _old_peers]
        for _name in ([] if hasattr(_stored, "get") and _pg in _stored else [_pg]) + _new:
            if _nfa_yaml11_name_error(_name):
                return _nfa_yaml11_name_error(_name)
        for _peer in _new:
            if set(str(_peer)) & set(" ,;\t{}"):
                return f"\"{_peer}\" is no port and no address. Name one neighbor per line."
    return None

def _nfa_yaml11_ref(_yaml, _kind, _name):
    # _name the way group_vars/all/<_kind>.yaml writes the key of that
    # profile. Ansible reads a plain yes/no/on/off key as a boolean, and only
    # a reference that is written plain as well still finds the profile.
    import os as _ros
    _rfile = _ros.path.join(_ros.environ.get("ANSIBLE_DIR", _ros.path.expanduser("~/ansible")),
                            "inventory", "group_vars", "all", _kind + ".yaml")
    return _nfa_yaml11().yaml11_reference(_yaml, _rfile, _kind, _name)'
# Recoverable multi-file commit. acquire_lock recovers interrupted writes
# before any reader builds a new inventory mutation.
NFA_ATOMIC_WRITE_DEF='def _atomic_write_many(_yaml, _writes):
    import os as _aos
    import sys as _asys
    _asys.path.insert(0, _aos.environ.get("NFA_DIR", ""))
    try:
        from fabric_transactions import atomic_write_many
    except ModuleNotFoundError:
        from nfa.fabric_transactions import atomic_write_many
    atomic_write_many(_yaml, _writes, _aos.environ["ANSIBLE_DIR"])'
# Shared last-resort error trap for the mutation heredocs below: an uncaught
# exception must still produce a JSON error body instead of an empty CGI
# response (the traceback keeps going to stderr for the nginx error log).
NFA_JSON_EXCEPTHOOK_DEF='import sys as _hsys
def _nfa_json_excepthook(_etype, _evalue, _etb):
    import json as _hjson
    import traceback as _htb
    _htb.print_exception(_etype, _evalue, _etb, file=_hsys.stderr)
    print(_hjson.dumps({"success": False, "error": "{}: {}".format(_etype.__name__, _evalue)}))
_hsys.excepthook = _nfa_json_excepthook'
# Shared input validators for the inventory-mutating python heredocs below.
# Every free-form value that a template renders raw must pass one of these
# before any file is written (returns None/False on invalid input).
NFA_VALIDATORS_DEF='def _v_int_range(_val, _lo, _hi):
    # Strict integer (rejects bool/float/garbage strings) within [_lo, _hi]
    if isinstance(_val, bool):
        return None
    try:
        _num = int(str(_val).strip())
    except (TypeError, ValueError):
        return None
    return _num if _lo <= _num <= _hi else None

def _v_ip_interface(_val):
    # IP address with optional /prefix (e.g. 10.0.0.1/31); returns str or None
    import ipaddress as _vip
    try:
        _vip.ip_interface(str(_val).strip())
    except (TypeError, ValueError):
        return None
    return str(_val).strip()

def _v_ip_network(_val):
    # Subnet/CIDR; returns the ipaddress network object or None
    import ipaddress as _vip
    try:
        return _vip.ip_network(str(_val).strip(), strict=False)
    except (TypeError, ValueError):
        return None

def _v_ip_address(_val):
    # Bare IP address (no /prefix); returns str or None
    import ipaddress as _vip
    try:
        _vip.ip_address(str(_val).strip())
    except (TypeError, ValueError):
        return None
    return str(_val).strip()

def _v_str_list(_val):
    # List of non-empty strings; rejects scalars (a bare string would be
    # iterated per-character by the templates). Returns cleaned list or None.
    if not isinstance(_val, list):
        return None
    _out = [str(_x).strip() for _x in _val]
    if any(not _x for _x in _out):
        return None
    return _out

def _v_name(_val):
    # Same charset as the existing device/profile name checks in this file
    import re as _vre
    return bool(_vre.match(r"^[A-Za-z0-9_.-]+$", str(_val)))

def _v_reserved_vrf(_val):
    # VRFs that Cumulus Linux owns; the role treats both as built in
    return str(_val) in ("mgmt", "default")

def _v_interface_vrf(_val):
    # A VRF is an interface on the switch, and these names have another one there
    import re as _vre
    return bool(_vre.fullmatch(r"\.\.?|lo|peerlink.*|br_default|(swp|eth|vlan|vxlan)[0-9].*", str(_val)))

def _v_mac(_val):
    import re as _vre
    return isinstance(_val, str) and bool(_vre.fullmatch(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", _val))

def _v_revision_conflict(_path, _expected):
    # Answer for a save whose form was filled from an older state of _path,
    # else None. The readers hand out the sha256 of the file bytes they
    # parsed and the page posts it back as expected_revision; a caller that
    # sends none is not checked. Call it under the config lock, before the
    # file is loaded.
    if _expected is None:
        return None
    if not isinstance(_expected, str):
        return {"success": False, "error": "Invalid expected_revision"}
    import hashlib as _vh
    import os as _vos
    try:
        with open(_path, "rb") as _vf:
            _cur = _vh.sha256(_vf.read()).hexdigest()
    except OSError:
        _cur = ""
    if _cur == _expected:
        return None
    return {"success": False, "conflict": True, "current_revision": _cur,
            "error": _vos.path.basename(_path) + " was changed on the server after this page loaded it. Nothing was saved. Reload to see the current values, then repeat your change."}

def _v_new_bond_name_error(_name, _host_data):
    # Error text for a bond name that is about to be created, else None.
    # 15 characters is the Linux interface name limit, a dot would read as a
    # sub-interface, and the reserved names are interface keys the role or
    # the switch already owns.
    import re as _vre
    _name = str(_name)
    if not _vre.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,14}", _name):
        return "Invalid bond name: use 1-15 characters, starting with a letter, then letters, digits, _ or -"
    # bonding_ports.j2 renders the name as an unquoted key (true, null)
    _yaml_err = _nfa_yaml11_name_error(_name)
    if _yaml_err:
        return _yaml_err
    if _vre.fullmatch(r"lo|mgmt|peerlink|br_default|(swp|eth|vlan|vxlan)[0-9].*", _name):
        return "Bond name " + _name + " is reserved for another interface type"
    _ifaces = _host_data.get("interfaces") if hasattr(_host_data, "get") else None
    if hasattr(_ifaces, "keys") and _name in _ifaces:
        return "Bond name " + _name + " is already used by an interface on this device"
    _vrfs = _host_data.get("vrfs") if hasattr(_host_data, "get") else None
    if hasattr(_vrfs, "keys") and _name in _vrfs:
        return "Bond name " + _name + " is already used by a VRF on this device"
    return None

def _v_evpn_mh_id(_raw, _bond_name, _bonds):
    # Returns (id, error); id is None when the field is empty. 1-16777215 is
    # the NVUE range of evpn multihoming segment local-id, and two bonds of
    # one device with the same id render the same ethernet segment.
    if _raw is None or str(_raw).strip() == "":
        return None, None
    _num = _v_int_range(_raw, 1, 16777215)
    if _num is None:
        return None, "EVPN MH ID must be a whole number between 1 and 16777215"
    if hasattr(_bonds, "items"):
        for _on, _ob in _bonds.items():
            if _on == _bond_name or not hasattr(_ob, "get"):
                continue
            if _v_int_range(_ob.get("evpn_mh_id"), 1, 16777215) == _num:
                return None, "EVPN MH ID " + str(_num) + " is already used by bond " + str(_on) + " on this device"
    return _num, None

def _v_evpn_mh_in_group_vars(_ansible_dir, _yaml):
    # bonding_ports.j2 renders the ethernet segment of a bond only when
    # evpn_mh is defined. A block at the top level of a group_vars file
    # defines it for hosts this API cannot enumerate, so the callers stand
    # down when one exists.
    import glob as _vglob
    import os as _vos
    _gv = _vos.path.join(_ansible_dir, "inventory", "group_vars")
    for _p in _vglob.glob(_vos.path.join(_gv, "**", "*.yaml"), recursive=True) + _vglob.glob(_vos.path.join(_gv, "**", "*.yml"), recursive=True):
        try:
            with open(_p, "r") as _vf:
                _cfg = _yaml.load(_vf) or {}
        except Exception:
            continue
        if hasattr(_cfg, "keys") and "evpn_mh" in _cfg:
            return True
    return False

# In-place edits of a ruamel mapping. ruamel stores the full-line comments
# and blank lines that follow a value on that value, so deleting the key or
# replacing its list also deletes the lines after it, and a key added at the
# end lands behind them. _yaml_set and _yaml_del move those lines instead.
# Best effort: comment plumbing differs between ruamel versions, so any
# failure falls back to the plain assignment or del and never blocks a save.
def _yaml_own_keys(_map):
    # The keys stored in the mapping itself: a merge key (<<) also shows
    # the keys of the mapping it points to, which belong to that mapping
    if hasattr(_map, "non_merged_items"):
        return [_k for _k, _v in _map.non_merged_items()]
    return list(_map.keys())

def _yaml_anchored(_node):
    # An anchored collection is shared with its aliases, so it is neither
    # rewritten in place nor searched for the lines that follow one use
    return getattr(_node.yaml_anchor(), "value", None) is not None

def _yaml_tail_slot(_map, _key):
    # Where the lines that follow the value of _map[_key] are stored: on the
    # key for a scalar or a flow collection, else on the last entry of the
    # block collection. Returns (holder, key, slot index).
    _val = _map[_key]
    while hasattr(_val, "ca") and not _val.fa.flow_style() and not _yaml_anchored(_val):
        _last = _yaml_own_keys(_val)[-1:] if hasattr(_val, "keys") else list(range(len(_val)))[-1:]
        if not _last:
            break
        _map, _key = _val, _last[0]
        _val = _map[_key]
    return _map, _key, (2 if hasattr(_map, "keys") else 0)

def _yaml_tail_take(_map, _key):
    # Detach and return the lines that follow the value of _map[_key]; the
    # end-of-line comment of the value stays where it is.
    _holder, _k, _slot = _yaml_tail_slot(_map, _key)
    _tok = (_holder.ca.items.get(_k) or [None] * 4)[_slot]
    _head, _nl, _rest = _tok.value.partition(chr(10)) if _tok is not None else ("", "", "")
    # Only comment lines and blank lines are ever moved
    if not _rest or any(_l.strip() and not _l.lstrip().startswith("#") for _l in _rest.split(chr(10))):
        return ""
    _tok.value = _head + _nl
    return _rest

def _yaml_tail_give(_map, _key, _rest):
    # Put lines returned by _yaml_tail_take behind the value of _map[_key]
    if not _rest:
        return
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken
    _holder, _k, _slot = _yaml_tail_slot(_map, _key)
    _toks = _holder.ca.items.setdefault(_k, [None, None, None, None])
    if _toks[_slot] is None:
        _toks[_slot] = CommentToken(chr(10) + _rest, CommentMark(0), None)
    else:
        _head = _toks[_slot].value
        _toks[_slot].value = _head + ("" if _head.endswith(chr(10)) else chr(10)) + _rest

def _yaml_commented(_node):
    # A plain dict or list cannot carry the lines behind its last entry
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    if isinstance(_node, dict) and not hasattr(_node, "ca"):
        _out = CommentedMap()
        for _k, _v in _node.items():
            _out[_k] = _yaml_commented(_v)
        return _out
    if isinstance(_node, list) and not hasattr(_node, "ca"):
        _out = CommentedSeq()
        for _v in _node:
            _out.append(_yaml_commented(_v))
        return _out
    return _node

# (parent, key) of the empty mappings that _yaml_set has given lines to: these
# go behind the first entry, or they would stand between the key and the entry
_yaml_waiting = []

def _yaml_lead(_parent, _pkey, _lead):
    # Puts lines between the key _pkey and the first entry of its collection
    if not _lead:
        return
    try:
        from ruamel.yaml.error import CommentMark
        from ruamel.yaml.tokens import CommentToken
        _toks = _parent.ca.items.setdefault(_pkey, [None, None, None, None])
        _toks[3] = (_toks[3] or []) + [CommentToken(_lead, CommentMark(0), None)]
    except Exception:
        pass

def _yaml_set(_map, _key, _value):
    # _map[_key] = _value. A new key goes in front of the lines that follow
    # the mapping. A stored list is rewritten in place: entries that stay
    # keep their comments and the lines after the list stay after it. The
    # lines in front of an entry introduce it. Those of one that goes stand
    # in front of the next one that stays, as when a key goes (_yaml_del).
    _rest = ""
    try:
        _own = _yaml_own_keys(_map)
        if _key not in _own:
            if _own:
                _rest = _yaml_tail_take(_map, _own[-1])
            else:
                _rest = "".join(_yaml_tail_take(_p, _k) for _p, _k in _yaml_waiting if _p.get(_k) is _map)
        else:
            _seq = _map[_key]
            _rest = _yaml_tail_take(_map, _key)
            if (hasattr(_seq, "ca") and isinstance(_seq, list) and not _yaml_anchored(_seq)
                    and isinstance(_value, list) and _value):
                _was, _new = [str(_item) for _item in _seq], [str(_item) for _item in _value]
                _lines = [""] + [_yaml_tail_take(_seq, _i) for _i in range(len(_was) - 1)]
                _notes = dict(_seq.ca.items)
                if _was[0] != _new[0] and _notes.get(0) and _notes[0][1]:
                    # ruamel 0.17 holds the lines above the first entry of a
                    # list that starts at the column of its key on that entry
                    _lines[0] = "".join(" " * _t.start_mark.column + _t.value for _t in _notes[0][1])
                    _notes[0][1] = None
                _seq.ca.items.clear()
                while len(_seq):
                    del _seq[len(_seq) - 1]
                for _item in _value:
                    _seq.append(_yaml_commented(_item))
                _front, _open = {}, ""
                for _i, _item in enumerate(_was):
                    _open += _lines[_i]
                    if _item in _new and _new.index(_item) not in _front:
                        _front[_new.index(_item)] = _open
                        _open = ""
                        if _i in _notes:
                            _seq.ca.items[_new.index(_item)] = _notes[_i]
                _rest = _open + _rest
                for _i, _text in _front.items():
                    if _i:
                        _yaml_tail_give(_seq, _i - 1, _text)
                    else:
                        _yaml_lead(_map, _key, _text)
                _value = _seq
        # Lines may have to stand behind it later as well
        _value = _yaml_commented(_value)
    except Exception:
        pass
    _map[_key] = _value
    try:
        _yaml_tail_give(_map, _key, _rest)
        if _rest and hasattr(_map[_key], "ca") and not len(_map[_key]):
            _yaml_waiting.append((_map, _key))
    except Exception:
        pass

def _yaml_merged(_map):
    # The mappings that _map takes keys from with a merge key (<<: *srv)
    _merge = getattr(_map, "merge", None) or []
    return [_m[1] if isinstance(_m, tuple) else _m for _m in (_merge if isinstance(_merge, list) else getattr(_merge, "value", None) or [])]

def _yaml_own_copy(_root, _map, _key, *_below):
    # _map[_key], as a collection of its own when the document _root holds the
    # same one in another place (swp2: *srv, or what <<: *srv brings in): an
    # edit of one port changed all ports that are written this way, and the
    # answer named one. _below: the keys under it that are edited with it.
    _node, _uses, _todo, _seen = _map[_key], 0, [_root], set()
    while _todo:
        _at = _todo.pop()
        for _v in (list(_at.values()) + _yaml_merged(_at) if hasattr(_at, "values") else _at):
            _uses += _v is _node
            if (hasattr(_v, "values") or isinstance(_v, list)) and id(_v) not in _seen:
                _seen.add(id(_v))
                _todo.append(_v)
    if _uses > 1 and (hasattr(_node, "items") or isinstance(_node, list)):
        _copy = _nfa_yaml11().unshared(_node)
        if _key not in _yaml_own_keys(_map):
            # From a merge key: one of its own is over it
            _yaml_set(_map, _key, _copy)
        else:
            _rest = _yaml_tail_take(_map, _key)
            try:
                if _map.lc.value(_key)[0] >= _map.lc.key(_key)[0]:
                    # It is written out here, and holds the lines that follow it
                    _rest += _yaml_tail_take(_node, _yaml_own_keys(_node)[-1])
            except (AttributeError, IndexError, KeyError, TypeError):
                pass
            _map[_key] = _copy
            _yaml_tail_give(_map, _key, _rest)
    if _below and hasattr(_map[_key], "get") and _map[_key].get(_below[0]) is not None:
        _yaml_own_copy(_root, _map[_key], *_below)
    return _map[_key]

def _yaml_del(_map, _key):
    # del _map[_key]; the lines that follow the key move behind the key
    # before it (the first key of a mapping has none to move them to).
    try:
        _own = _yaml_own_keys(_map)
        _pos = _own.index(_key)
        if _pos > 0:
            _yaml_tail_give(_map, _own[_pos - 1], _yaml_tail_take(_map, _key))
    except Exception:
        pass
    del _map[_key]

def _v_each_device(_data, _assign):
    # The answer of an action that takes a "device" or a list of "devices": a
    # page gives a VLAN or a VRF to hundreds of switches. Each host file stays
    # a write of its own, and a device that refuses does not keep it from the
    # others. The time goes into reading and writing these files, so a few are
    # done at once; what the first one has read is there for all of them.
    import multiprocessing as _vmp
    import os as _vos
    _devices = _data.get("devices")
    if _devices is None:
        return _assign(_data.get("device", ""))
    if not isinstance(_devices, list) or not _devices or not all(isinstance(_d, str) for _d in _devices):
        return {"success": False, "error": "devices must be a list of device names"}
    def _one(_device):
        try:
            return dict(_assign(_device), device=_device)
        except Exception as _e:
            return {"success": False, "device": _device, "error": "{}: {}".format(type(_e).__name__, _e)}
    _devices = list(dict.fromkeys(_devices))
    _done = {_devices[0]: _one(_devices[0])}
    _fork = _vmp.get_context("fork")
    _count = min(4, _vos.cpu_count() or 1, len(_devices) - 1)
    _workers = []
    for _i in range(_count):
        _end, _send = _fork.Pipe(duplex=False)
        _workers.append((_end, _fork.Process(
            target=lambda _part, _to: _to.send([_one(_d) for _d in _part]),
            args=(_devices[1 + _i::_count], _send))))
        _workers[-1][1].start()
        _send.close()
    for _end, _worker in _workers:
        try:
            _done.update((_r["device"], _r) for _r in _end.recv())
        except EOFError:
            pass    # it was ended: its devices have no answer
        _worker.join()
    _results = [_done.get(_d) or {"success": False, "device": _d, "error": "was interrupted, try again"}
                for _d in _devices]
    return {"success": all(_r["success"] for _r in _results), "results": _results}

def _v_unknown_devices(_names):
    # Refuse device names not present in the Ansible inventory or host_vars
    # (a typo would silently create an orphan host_vars file no host uses).
    # Empty result when the known set cannot be determined, so unusual
    # setups (no inventory yet, one that is no INI file) are not locked out.
    import os as _vos
    _known, _read = set(), ""
    _adir = _vos.environ.get("ANSIBLE_DIR", "")
    if _adir:
        for _inv in (_vos.path.join(_adir, "inventory", "inventory.ini"),
                     _vos.path.join(_adir, "inventory", "hosts")):
            if not _vos.path.isfile(_inv):
                continue
            try:
                with open(_inv, errors="replace") as _vf:
                    _in_group = False
                    for _ln in _vf:
                        _ln = _ln.strip()
                        if not _ln or _ln.startswith("#"):
                            continue
                        if _ln.startswith("["):
                            _ln = _ln.partition("#")[0].rstrip()
                            _in_group = _ln.endswith("]") and ":" not in _ln
                            _read = _vos.path.basename(_inv)
                            continue
                        if _in_group:
                            _known.add(_ln.split()[0])
            except OSError:
                pass
            break
        try:
            for _fn in _vos.listdir(_vos.path.join(_adir, "inventory", "host_vars")):
                if _fn.endswith((".yaml", ".yml")):
                    _known.add(_fn.rsplit(".", 1)[0])
        except OSError:
            pass
        try:
            # Who stands in hosts.yml, or comes from a script or a plugin, is not known here
            if any(_fn != _read and not _fn.startswith(".") and _vos.path.isfile(_vos.path.join(_adir, "inventory", _fn))
                   and _vos.path.splitext(_fn)[1] in ("", ".ini", ".yml", ".yaml", ".toml", ".py", ".sh")
                   for _fn in _vos.listdir(_vos.path.join(_adir, "inventory"))):
                return []
        except OSError:
            pass
    if not _known:
        return []
    # A host can stand there in a range, leaf[01:04]. Needs NFA_REF_SCAN_DEF
    _known.update(_inventory_host_names(_vos.path.join(_adir, "inventory"), [str(_n) for _n in _names]))
    return [_n for _n in _names if str(_n) not in _known]'
# Shared VLAN checks for the create-vlan / bulk-create-vlans / assign-vlans
# heredocs below: what the role refuses later (preflight_asserts.yml,
# svi_ports.j2) is refused here, before anything is written. Device facts are
# read from host_vars; a check whose input may come from group_vars stands
# down instead of refusing.
NFA_VLAN_CHECK_DEF='def _vc_hosts(_ansible_dir, _yaml):
    # [(hostname, host_vars mapping)]; unparsable files are skipped. A device
    # with both extensions is there once for each file: Ansible loads its
    # .yml and NFA edits its .yaml, so what either defines is checked.
    import glob as _cglob
    import os as _cos
    _hv_dir = _cos.path.join(_ansible_dir, "inventory", "host_vars")
    _out = []
    for _p in sorted(_cglob.glob(_cos.path.join(_hv_dir, "*.yaml"))) + sorted(_cglob.glob(_cos.path.join(_hv_dir, "*.yml"))):
        _h = _cos.path.basename(_p).rsplit(".", 1)[0]
        try:
            _cfg = _vc_load_ro(_p, _yaml)
        except Exception:
            continue
        if hasattr(_cfg, "get"):
            _out.append((_h, _cfg))
    return _out

def _vc_load_ro(_p, _yaml):
    # One inventory file for a check that only reads it: PyYAML, as Ansible
    # reads it, taking the tags Ansible adds (!vault, !unsafe). The
    # round-trip loader is many times slower, which adds up over every host
    # file; it is the fallback for a file PyYAML rejects.
    try:
        import yaml as _cy
        class _Loader(getattr(_cy, "CSafeLoader", _cy.SafeLoader)):
            pass
        def _any_tag(_ld, _suffix, _node):
            if isinstance(_node, _cy.MappingNode):
                return _ld.construct_mapping(_node, deep=True)
            if isinstance(_node, _cy.SequenceNode):
                return _ld.construct_sequence(_node, deep=True)
            return _ld.construct_scalar(_node)
        _Loader.add_multi_constructor("!", _any_tag)
        with open(_p, "r") as _cf:
            return _cy.load(_cf, Loader=_Loader) or {}
    except Exception:
        with open(_p, "r") as _cf:
            return _yaml.load(_cf) or {}

def _vc_vlan_defs(_profiles, _hosts):
    # Every VLAN definition the role can render: [(where, vlan id, config)]
    _defs = []
    if hasattr(_profiles, "items"):
        for _pn, _pd in _profiles.items():
            _pv = _pd.get("vlans") if hasattr(_pd, "get") else None
            if hasattr(_pv, "items"):
                for _vid, _vc in _pv.items():
                    if hasattr(_vc, "get"):
                        _defs.append(("profile " + str(_pn), _vid, _vc))
    for _h, _cfg in _hosts:
        _vu = _cfg.get("vlan_unique")
        if not hasattr(_vu, "items"):
            continue
        for _gn, _g in _vu.items():
            _gv = _g.get("vlans") if hasattr(_g, "get") else None
            if hasattr(_gv, "items"):
                for _vid, _vc in _gv.items():
                    if hasattr(_vc, "get"):
                        _defs.append((str(_h) + " vlan_unique." + str(_gn), _vid, _vc))
    return _defs

def _vc_vni_conflict(_vni, _vlan_id, _defs):
    # An L2VNI maps exactly one VLAN id. Returns the error text or None.
    for _where, _vid, _vc in _defs:
        if _vc.get("l2vni") is not None and str(_vc.get("l2vni")) == str(_vni) and str(_vid) != str(_vlan_id):
            return "L2VNI {} is already used by VLAN {} ({})".format(_vni, _vid, _where)
    return None

def _vc_subnet_conflict(_addrs, _vrf, _vlan_id, _defs):
    # An SVI subnet belongs to one VLAN id per VRF. Returns the error text or None.
    import ipaddress as _cip
    _mine = []
    for _a in _addrs:
        if _a:
            try:
                _mine.append((_a, _cip.ip_interface(str(_a).strip()).network))
            except ValueError:
                pass
    for _where, _vid, _vc in _defs:
        if str(_vid) == str(_vlan_id) or str(_vc.get("vrf") or "default") != str(_vrf):
            continue
        for _k in ("ip", "vrr_vip", "even_ip", "odd_ip"):
            if not _vc.get(_k):
                continue
            try:
                _net = _cip.ip_interface(str(_vc.get(_k)).strip()).network
            except ValueError:
                continue
            for _a, _n in _mine:
                if _n.version == _net.version and _n.overlaps(_net):
                    return "SVI address {} overlaps {} of VLAN {} ({}) in VRF {}".format(_a, _vc.get(_k), _vid, _where, _vrf)
    return None

def _vc_address_problem(_single, _vip, _even, _odd):
    # Why these cannot be the addresses of one SVI: no prefix length, or a VRR
    # VIP and switch addresses that are not different ones of one subnet.
    # Returns the error text or None. An empty field is no problem here.
    import ipaddress as _cip
    _seen = []
    for _label, _text in (("gateway IP", _single), ("VRR VIP", _vip), ("even IP", _even), ("odd IP", _odd)):
        if not _text:
            continue
        if "/" not in str(_text):
            return "The {} {} has no prefix length, such as /24".format(_label, _text)
        try:
            _a = _cip.ip_interface(str(_text).strip())
        except ValueError:
            continue
        for _other, _b in _seen:
            if _a.ip == _b.ip:
                return "The {} and the {} are the same address, {}".format(_other, _label, _a.ip)
            if _a.version != _b.version or _a.ip not in _b.network and _b.ip not in _a.network:
                return "The {} {} is not in the subnet of the {} {}".format(_label, _text, _other, _b)
        _seen.append((_label, _a))
    return None

def _vc_half_pair(_even, _odd):
    # Why an even IP without an odd one, or the other way round, is no pair:
    # the role takes the address of a switch from the two together
    if bool(_even) == bool(_odd):
        return None
    return "The {} IP is missing: each switch of a pair takes one of the two".format("odd" if _even else "even")

def _vc_assign_problems(_device, _host, _names, _profiles, _inherited):
    # Why the profiles in _names cannot join the vlan_templates of _device:
    # the duplicate VLAN id and VRF reference asserts of preflight_asserts.yml
    # and the SVI address selection of svi_ports.j2. Empty list = assignable.
    # _inherited is the result of _inherited_vars: what the file of the device
    # does not set comes from its groups. What is not sure is not judged.
    _unset = (None, "", True)
    def _set(_k):
        return _k in _host or _k in _inherited
    def _var(_k):
        return _host.get(_k) if _k in _host else _inherited.get(_k, _unset)[0]
    def _sure(_k):
        return _k in _host or _inherited.get(_k, _unset)[2]
    if not hasattr(_host, "get"):
        return ["host_vars of {} is not a mapping; NFA cannot assign a VLAN to it".format(_device)]
    _out = []
    _cur = _host.get("vlan_templates")
    if _cur is not None and not isinstance(_cur, list):
        return ["vlan_templates of {} is not a list; NFA cannot assign a VLAN to it".format(_device)]
    _cur = [str(_x) for _x in _cur] if isinstance(_cur, list) else []
    _have = {}
    _vu = _host.get("vlan_unique")
    if hasattr(_vu, "items"):
        for _gn, _g in _vu.items():
            _gv = _g.get("vlans") if hasattr(_g, "get") else None
            if hasattr(_gv, "keys"):
                for _vid in _gv.keys():
                    _have.setdefault(str(_vid), "vlan_unique." + str(_gn))
    for _pn in _cur:
        _pd = _profiles.get(_pn) if hasattr(_profiles, "get") else None
        _pv = _pd.get("vlans") if hasattr(_pd, "get") else None
        if hasattr(_pv, "keys"):
            for _vid in _pv.keys():
                _have.setdefault(str(_vid), "profile " + _pn)
    _known_vrfs = None
    _hv = _var("vrfs")
    if _sure("vrfs"):
        _known_vrfs = set(str(_k) for _k in _hv.keys()) if hasattr(_hv, "keys") else set()
        _known_vrfs.update(("default", "mgmt"))
    # The VLANs of the L3VNIs: the role reads one mapping, that of the device or of a group
    _map = _var("vxlan_int") if _sure("vxlan_int") else None
    _l3_vlans = dict((str(_vid), str(_vrf)) for _vrf, _vid in (_map.items() if hasattr(_map, "items") else ()) if str(_vrf) in (_known_vrfs or ()))
    _pair_known = all(_sure(_k) for _k in ("vrr_ip", "mlag", "evpn_mh"))
    _paired = _set("mlag") or _set("evpn_mh")
    _side = None
    _hint = None
    _vi = _var("vrr_ip")
    _ml = _var("mlag")
    _mh = _var("evpn_mh")
    if _vi is not None:
        if _vi in ("even", "odd"):
            _side = _vi
        else:
            _hint = "vrr_ip is {}, expected even or odd".format(_vi)
    elif hasattr(_ml, "get") and _ml.get("priority") is not None:
        if _ml.get("priority") == 1000:
            _side = "even"
        elif _ml.get("priority") == 2000:
            _side = "odd"
        else:
            _hint = "mlag.priority {} is neither 1000 (even) nor 2000 (odd); set vrr_ip: even|odd in its host_vars".format(_ml.get("priority"))
    elif hasattr(_mh, "get") and _mh.get("df_preference") is not None:
        if _mh.get("df_preference") == 40000:
            _side = "even"
        elif _mh.get("df_preference") == 10000:
            _side = "odd"
        else:
            _hint = "evpn_mh.df_preference {} is neither 40000 (even) nor 10000 (odd); set vrr_ip: even|odd in its host_vars".format(_mh.get("df_preference"))
    for _pn in list(dict.fromkeys(_names)):
        if _pn in _cur:
            continue
        _pd = _profiles.get(_pn) if hasattr(_profiles, "get") else None
        if not hasattr(_pd, "get"):
            _out.append("VLAN profile {} does not exist".format(_pn))
            continue
        _pv = _pd.get("vlans")
        if not hasattr(_pv, "items"):
            continue
        for _vid, _vc in _pv.items():
            _tag = "VLAN {} (profile {})".format(_vid, _pn)
            if str(_vid) in _have:
                _out.append("{} is already defined on {} by {}; a VLAN id can come from one source only".format(_tag, _device, _have[str(_vid)]))
                continue
            _have[str(_vid)] = "profile " + _pn
            if str(_vid) in _l3_vlans:
                _out.append("{} is the VLAN of the L3VNI of VRF {} on {}; servers need another VLAN ID".format(_tag, _l3_vlans[str(_vid)], _device))
                continue
            if not hasattr(_vc, "get"):
                continue
            _vrf = _vc.get("vrf")
            if _vrf is not None and _known_vrfs is not None and str(_vrf) not in _known_vrfs:
                _out.append("{} uses VRF {}, which is not defined on {}; assign the VRF to the device first".format(_tag, _vrf, _device))
            if not _pair_known:
                continue
            # The template picks an IPv4 address when the VLAN has an IPv4 key,
            # and an IPv6 address when a VLAN that renders an SVI has ipv6 set
            _families = []
            if any(_k in _vc for _k in ("ip", "vrr_vip", "even_ip", "odd_ip")):
                _families.append(("ip", "even_ip", "odd_ip", "IP pair", "gateway IP", "IP", "; edit the VLAN and enable VRR with an even and an odd IP", "edit the VLAN and add them"))
            if _vc.get("ipv6") and any(_k in _vc for _k in ("ip", "vrr_vip", "even_ip", "odd_ip", "ip6", "vrr_vip6", "even_ip6", "odd_ip6")):
                _families.append(("ip6", "even_ip6", "odd_ip6", "IPv6 pair", "IPv6 address", "IPv6 address", "; add even_ip6 and odd_ip6 to the VLAN in inventory/group_vars/all/vlan_profiles.yaml", "add them to the VLAN in inventory/group_vars/all/vlan_profiles.yaml"))
            for _single, _even, _odd, _pair_text, _single_text, _pick_text, _remedy, _add_text in _families:
                _has_pair = _even in _vc and _odd in _vc
                if _has_pair and (_side is not None or _hint is not None):
                    if _side is None:
                        _out.append("{} has an even/odd {}, but the side of {} cannot be decided: {}".format(_tag, _pair_text, _device, _hint))
                elif not _paired and _single in _vc:
                    pass
                elif _paired and _has_pair:
                    _out.append("{} has an even/odd {}, but the side of {} cannot be decided: it has no vrr_ip, mlag.priority or evpn_mh.df_preference; set vrr_ip: even|odd in its host_vars".format(_tag, _pair_text, _device))
                elif _paired:
                    _out.append("{} has no even/odd {}, but {} is an MLAG/EVPN-MH member and cannot use a single {}{}".format(_tag, _pair_text, _device, _single_text, _remedy))
                elif _has_pair:
                    _out.append("{} has no single {}, and {} is not an MLAG/EVPN-MH member and has no vrr_ip (even|odd) to pick an even/odd {}".format(_tag, _single_text, _device, _pick_text))
                else:
                    # Neither kind of address (e.g. a VRR VIP only): a vrr_ip on
                    # the device would not help, the VLAN itself lacks the address
                    _out.append("{} has neither a single {} nor an even/odd {}, so {} has no address to use; {}".format(_tag, _single_text, _pair_text, _device, _add_text))
    return _out

def _vc_new_profile_problems(_ansible_dir, _yaml, _device, _name, _profiles):
    # A profile that is being created for one device: why that device would
    # refuse it. _profiles already holds the new profile. Empty list = it fits.
    import os as _cos
    import re as _cre
    if not _cre.fullmatch("[A-Za-z0-9_.-]+", str(_device)):
        return ["Invalid device name"]
    _host = {}
    for _ext in (".yaml", ".yml"):
        _p = _cos.path.join(_ansible_dir, "inventory", "host_vars", str(_device) + _ext)
        if _cos.path.exists(_p):
            with open(_p, "r") as _cf:
                _host = _yaml.load(_cf) or {}
            break
    _base = _cos.path.join(_ansible_dir, "inventory")
    _taken = _inherited_problem(_base, _device, _host, "vlan_templates")
    return [_taken] if _taken else _vc_assign_problems(str(_device), _host, [_name], _profiles, _inherited_vars(_base, _device))'
# Shared in-use/rename scan helpers for the profile-mutating heredocs below:
# ONE walk over every inventory var file the templates read (host_vars
# *.yaml/*.yml + recursive group_vars) plus the ownership/selection guards
# built on top of it, so the delete/rename cascades never diverge on coverage.
NFA_REF_SCAN_DEF='def _ansible_var_files(_path, _top=False):
    # The files Ansible loads from a vars directory (its _get_dir_vars_files):
    # a name without an extension or with .yml, .yaml or .json, no hidden
    # file and no backup (~), and what the directories without an extension
    # hold, recursively. Directly in group_vars or host_vars (_top) a
    # directory is that of a group or a host whatever its name is.
    import os as _ros
    _found = []
    try:
        _names = sorted(_ros.listdir(_path))
    except OSError:
        return _found
    for _name in _names:
        if _name.startswith(".") or _name.endswith("~"):
            continue
        _ext = _ros.path.splitext(_name)[1]
        _full = _ros.path.join(_path, _name)
        if _ros.path.isdir(_full):
            if _top or not _ext:
                _found += _ansible_var_files(_full)
        elif _ros.path.isfile(_full) and _ext in ("", ".yml", ".yaml", ".json"):
            _found.append(_full)
    return _found

def _ansible_entity_files(_dir, _name):
    # The files Ansible loads for one group or host from group_vars or
    # host_vars (its find_vars_files), in the order it loads them: the first
    # that is there of <name> (a directory, read as above, or a file),
    # <name>.yml, <name>.yaml and <name>.json, and nothing of the others. Of
    # two of these files that set a variable the later one is in effect.
    import os as _ros
    for _ext in ("", ".yml", ".yaml", ".json"):
        _full = _ros.path.join(_dir, str(_name) + _ext)
        if _ros.path.isdir(_full):
            return _ansible_var_files(_full)
        if _ros.path.isfile(_full):
            return [_full]
    return []

def _dotted_var_files(_inventory_base, _kind):
    # Ansible looks for the exact inventory name before trying any suffix.
    # A dotted host or group may itself be the filename. Only use names in
    # the inventory, so notes and backup copies do not reserve VNIs.
    import os as _ros
    _dir = _ros.path.join(_inventory_base, _kind)
    try:
        _names = sorted(_ros.listdir(_dir))
    except OSError:
        return []
    _names = [_name for _name in _names
              if not _name.startswith(".") and not _name.endswith("~")
              and _ros.path.splitext(_name)[1] not in ("", ".yml", ".yaml", ".json")
              and _ros.path.isfile(_ros.path.join(_dir, _name))]
    if not _names:
        return []
    _declared = (_inventory_host_names(_inventory_base, _names) if _kind == "host_vars"
                 else _inventory_group_names(_inventory_base, _include_commented=True))
    return [_ros.path.join(_dir, _name) for _name in _names if _declared and _name in _declared]

def _iter_inventory_var_files(_inventory_base, _include_group_vars=True, _exclude=()):
    # host_vars *.yaml/*.yml plus (optionally) everything else Ansible loads:
    # group_vars, the files of host_vars/<device>/, a host file without an
    # extension or with .json, and the .yml of a device that has a .yaml as
    # well. Ansible loads such a directory or file for the device (and
    # instead of the file NFA edits: of <device>.yaml and <device>.yml it
    # takes the .yml). NFA edits one .yaml/.yml file per device, so the
    # others are no host file here: they are scanned with the group files,
    # so that what they define or name is found (_var_file_owner names them).
    # The file without an extension of a host with a dot in its name
    # (_dotted_var_files) is one of them.
    import glob as _rglob
    import os as _ros
    _hv_dir = _ros.path.join(_inventory_base, "host_vars")
    # a host may carry both extensions; .yaml wins when both exist
    _files = []
    _seen_stems = set()
    for _hp in _rglob.glob(_ros.path.join(_hv_dir, "*.yaml")) + _rglob.glob(_ros.path.join(_hv_dir, "*.yml")):
        _hstem = _ros.path.splitext(_ros.path.basename(_hp))[0]
        if _hstem in _seen_stems:
            continue
        _seen_stems.add(_hstem)
        _files.append(_hp)
    if _include_group_vars:
        _device_files = set(_ros.path.abspath(_p) for _p in _files)
        _files += [_p for _p in _ansible_var_files(_hv_dir, True)
                   if _ros.path.abspath(_p) not in _device_files]
        _files += _dotted_var_files(_inventory_base, "host_vars")
        _files += _ansible_var_files(_ros.path.join(_inventory_base, "group_vars"), True)
        _files += _dotted_var_files(_inventory_base, "group_vars")
    _skip = set(_ros.path.abspath(_p) for _p in _exclude)
    return [_p for _p in _files if _ros.path.abspath(_p) not in _skip]

def _var_file_owner(_p, _inventory_base):
    # The device a reference found in _p is reported for: the directory of
    # host_vars/<device>/<file>, else the stem of the file, as before. Only
    # an extension Ansible reads is taken off: host_vars/leaf1.dc1 is the
    # file of the host leaf1.dc1 (_dotted_var_files).
    import os as _ros
    _parts = _ros.path.relpath(_p, _inventory_base).split(_ros.sep)
    if len(_parts) > 2 and _parts[0] == "host_vars":
        return _parts[1]
    _stem, _ext = _ros.path.splitext(_ros.path.basename(_p))
    return _stem if _ext in (".yml", ".yaml", ".json") else _ros.path.basename(_p)

def _scan_bgp_profile_refs(_inventory_base, _yaml, _profile, _with_file=False):
    # Devices/VRFs whose vrfs.*.bgp.bgp_profile still points at _profile
    # (host_vars AND group_vars, which can also carry vrfs)
    import os as _ros
    _refs = []
    for _p in _iter_inventory_var_files(_inventory_base):
        try:
            _cfg = _read_inventory_yaml(_yaml, _p, _profile)
        except Exception:
            continue
        if not hasattr(_cfg, "get"):
            continue
        _vrfs = _cfg.get("vrfs")
        if not hasattr(_vrfs, "items"):
            continue
        for _vn, _vc in _vrfs.items():
            if hasattr(_vc, "get"):
                _bgp = _vc.get("bgp")
                if hasattr(_bgp, "get") and _bgp.get("bgp_profile") == _profile:
                    _refs.append({"device": _var_file_owner(_p, _inventory_base), "vrf": _vn})
                    if _with_file:
                        _refs[-1]["file"] = _p
    return _refs

def _scan_peer_group_refs(_inventory_base, _yaml, _profile, _groups):
    # Host-level BGP peers (vrfs.<vrf>.bgp.peers.<peer>.peer_group, which
    # Fabric Exit writes) of a VRF on _profile that name one of _groups.
    # roles/nvue_yaml refuses to render a device whose peer names a peer
    # group its profile does not have. A host_vars file stands for its
    # device; a group_vars file is named by its path.
    import os as _ros
    _want = set(str(_g) for _g in _groups)
    _hv_dir = _ros.path.abspath(_ros.path.join(_inventory_base, "host_vars"))
    _refs, _own = [], {}
    for _p in sorted(_iter_inventory_var_files(_inventory_base)):
        try:
            _cfg = _read_inventory_yaml(_yaml, _p, _profile, *_want)
        except Exception:
            continue
        if _ros.path.dirname(_ros.path.abspath(_p)) == _hv_dir:
            _dev = _ros.path.basename(_p).rsplit(".", 1)[0]
            _own[_dev] = _cfg
        else:
            _dev = _ros.path.relpath(_p, _inventory_base)
        _vrfs = _cfg.get("vrfs") if hasattr(_cfg, "get") else None
        if not hasattr(_vrfs, "items"):
            continue
        for _vn, _vc in _vrfs.items():
            _bgp = _vc.get("bgp") if hasattr(_vc, "get") else None
            if not hasattr(_bgp, "get") or _bgp.get("bgp_profile") != _profile:
                continue
            _peers, _dynamic = _bgp.get("peers"), _bgp.get("dynamic_neighbor")
            _ranges = _dynamic.get("listen_range") if hasattr(_dynamic, "get") else None
            _named = [(str(_pr), _pc.get("peer_group") if hasattr(_pc, "get") else None)
                      for _pr, _pc in (_peers.items() if hasattr(_peers, "items") else ())]
            # The role refuses the settings a device gives a group, and the group of a listen range, as well
            for _key, _over in (("peer_group_overrides", _bgp.get("peer_group_overrides")), ("bgp_peer_group_overrides", _cfg.get("bgp_peer_group_overrides"))):
                _named += [(_key, _pg) for _pg in (_over if hasattr(_over, "keys") else ())]
            _named += [("listen_range " + str(_net), _pg) for _net, _pg in (_ranges.items() if hasattr(_ranges, "items") else ())]
            _refs += [{"device": _dev, "vrf": str(_vn), "peer": _pr, "peer_group": str(_pg)}
                      for _pr, _pg in _named if _pg is not None and str(_pg) in _want]
    # The VRFs of a device and the settings it gives a group can stand in two files
    _files = [_ros.path.basename(_p).rsplit(".", 1)[0] for _p in _iter_inventory_var_files(_inventory_base, _include_group_vars=False)]
    for _dev, _cfg in list(_own.items()) + _other_devices(_inventory_base, _files):
        _over, _vrfs = (_host_var(_inventory_base, _dev, _cfg, _key) for _key in ("bgp_peer_group_overrides", "vrfs"))
        _named = [str(_pg) for _pg in (_over if hasattr(_over, "keys") else ()) if str(_pg) in _want]
        if not _named or not hasattr(_vrfs, "items"):
            continue
        _from, _vrfs_from = ("host_vars/" + _dev if _key in _cfg else _inherited_vars(_inventory_base, _dev)[_key][1] for _key in ("bgp_peer_group_overrides", "vrfs"))
        if _from == _vrfs_from and (_dev in _own or not _from.startswith("host_vars/")):
            continue    # one file: seen above
        for _vn, _vc in _vrfs.items():
            _bgp = _vc.get("bgp") if hasattr(_vc, "get") else None
            if hasattr(_bgp, "get") and _bgp.get("bgp_profile") == _profile:
                _refs += [{"device": _dev, "vrf": str(_vn), "peer": "bgp_peer_group_overrides in " + _from, "peer_group": _pg} for _pg in _named]
    return _refs

def _closed_files(_inventory_base, _include_group_vars=True):
    # What Ansible reads and the web server may not, by the path below the inventory:
    # files, and folders that it cannot look into
    import os as _ros
    _paths = _iter_inventory_var_files(_inventory_base, _include_group_vars)
    for _kind in ("host_vars", "group_vars") if _include_group_vars else ("host_vars",):
        _top = _ros.path.join(_inventory_base, _kind)
        _paths += [_top] + ([_ros.path.join(_at, _dir) for _at, _dirs, _names in _ros.walk(_top) for _dir in _dirs] if _include_group_vars else [])
    return sorted(_ros.path.relpath(_p, _inventory_base) for _p in _paths
                  if _ros.path.exists(_p) and not _ros.access(_p, _ros.R_OK | _ros.X_OK if _ros.path.isdir(_p) else _ros.R_OK))

def _refuse_unwritable(_inventory_base, _files, _name):
    # Before an action that rewrites every file with _name, or deletes what it
    # names. Ansible reads a file with a key that is there twice, with a warning,
    # and takes the last one; it reads two << and a tab behind a colon. The loader
    # that writes the file refuses all of them: the old name stayed there, and the
    # answer said "updated successfully". The file of a device that the web server
    # may not read was passed over in the same way. A closed file of another kind
    # is a vault as a rule, with passwords in it: _not_written_note names it.
    import json as _rjson
    import os as _ros
    import sys as _rsys
    import yaml as _ryaml
    def _refuse(_text):
        print(_rjson.dumps({"success": False, "error": _text}))
        _rsys.exit(0)
    _unread = _closed_files(_inventory_base, False)
    if _unread:
        _refuse("Nothing was changed. The web server may not read {}, and {} can stand there as well. Give it read access first.".format(_ref_summary(_unread, 5, ", "), _name))
    _bad, _last = [], False
    for _p in sorted(set(_ros.path.join(_inventory_base, _f) for _f in _files)):
        _file = _ros.path.relpath(_p, _inventory_base)
        with open(_p, "r") as _rf:
            _text = _rf.read()
        try:
            # The fast loader takes a tab for a blank, as Ansible does with it
            _todo, _done, _twice = [_ryaml.compose(_text, Loader=_ryaml.SafeLoader if chr(9) in _text else getattr(_ryaml, "CSafeLoader", _ryaml.SafeLoader))], set(), []
        except _ryaml.YAMLError as _e:
            _mark = getattr(_e, "problem_mark", None)
            if _mark and _text.split(chr(10))[_mark.line][_mark.column:].startswith(chr(9)):
                _bad.append("{} has a tab where blanks belong (line {})".format(_file, _mark.line + 1))
            continue
        while _todo:
            _node, _keys = _todo.pop(), set()
            if not isinstance(_node, _ryaml.CollectionNode) or id(_node) in _done:
                continue
            _done.add(id(_node))
            for _entry in _node.value:
                if isinstance(_entry, tuple):
                    _key, _entry = _entry
                    if (_key.tag, str(_key.value)) in _keys:
                        _twice.append((_key.start_mark.line + 1, str(_key.value)))
                    _keys.add((_key.tag, str(_key.value)))
                _todo.append(_entry)
        if _twice:
            _line, _key = min(_twice)
            _last = _last or _key != "<<"
            _bad.append("{} has {} twice (line {}{})".format(_file, _key, _line, "; <<: [*one, *other] is the same" if _key == "<<" else ""))
    if _bad:
        _refuse("Nothing was saved. {} stands in {} that NFA cannot write: {}{}. {} in Fabric Editor first.".format(
            _name, "a file" if len(_bad) == 1 else str(len(_bad)) + " files", "; ".join(_bad[:5]), " and " + str(len(_bad) - 5) + " more" if len(_bad) > 5 else "",
            "Ansible takes the last one. Remove the other one" if _last else "Correct this"))

def _vlan_template_files(_inventory_base, _yaml, _name):
    # The files whose vlan_templates name the VLAN profile
    _files = []
    for _p in _iter_inventory_var_files(_inventory_base):
        try:
            _cfg = _read_inventory_yaml(_yaml, _p, _name)
        except Exception:
            continue
        _list = _cfg.get("vlan_templates") if hasattr(_cfg, "get") else None
        if isinstance(_list, list) and _name in _list:
            _files.append(_p)
    return _files

def _why_not_read(_e):
    # For _not_written_note. The text of a YAML error is five lines, with the path on this server
    _mark, _what = getattr(_e, "problem_mark", None), str(getattr(_e, "problem", ""))
    return "{}, line {}".format(_what if "duplicate key" in _what else "no valid YAML", _mark.line + 1) if _mark else " ".join(str(_e).split())[:200]

def _names_it(_text, _name):
    # Whether a name stands in a text: VLAN_1 does not in one with VLAN_10
    import re as _rre
    return _rre.search("(?<![A-Za-z0-9_.-])" + _rre.escape(str(_name)) + "(?![A-Za-z0-9_.-])", _text) is not None

def _not_written_note(_inventory_base, _errors, _name):
    # For the answer of an action that could not write some of the files, or not
    # look into them
    _notes, _closed = [], _closed_files(_inventory_base)
    if _errors:
        _notes.append("{} still stands in {}, which NFA could not write. Change it there before you deploy.".format(
            _name, _ref_summary([_f + " (" + _why + ")" for _f, _why in sorted(_errors.items())], 5, ", ")))
    if _closed:
        _notes.append("NFA may not read {}. Look whether {} stands there.".format(_ref_summary(_closed, 5, ", "), _name))
    return " ".join(_notes)

def _broken_file_problem(_inventory_base, _yaml, _name, _what="deleted"):
    # Before _name is deleted because nothing uses it: a file that is no valid
    # YAML says that of nothing. None when _name stands in no such file.
    import os as _ros
    _broken = []
    for _p in _iter_inventory_var_files(_inventory_base):
        if not _ros.access(_p, _ros.R_OK):
            continue
        with open(_p, "r", errors="replace") as _rf:
            if not _names_it(_rf.read(), _name):
                continue
        try:
            _read_inventory_yaml(_yaml, _p, _name)
        except Exception as _e:
            _mark = getattr(_e, "problem_mark", None)
            _broken.append(_ros.path.relpath(_p, _inventory_base) + (" (line {})".format(_mark.line + 1) if _mark else ""))
    return "{} was not {}. It stands in {} no valid YAML, and may be in use there: {}. Correct {} in Fabric Editor first.".format(
        _name, _what, "a file that is" if len(_broken) == 1 else "files that are", _ref_summary(sorted(_broken), 5, ", "),
        "it" if len(_broken) == 1 else "them") if _broken else None

def _scan_port_profile_refs(_inventory_base, _yaml, _profile, _with_file=False):
    # Ports/bonds whose sw_port_profile still points at _profile (dangling
    # refs are silently skipped by swp_ports.j2/bonding_ports.j2, stripping
    # the bridge stanza from the port on the next deploy)
    import os as _ros
    _refs = []
    for _p in _iter_inventory_var_files(_inventory_base):
        try:
            _cfg = _read_inventory_yaml(_yaml, _p, _profile)
        except Exception:
            continue
        if not hasattr(_cfg, "get"):
            continue
        for _section in ("interfaces", "bonds"):
            _sect = _cfg.get(_section)
            if not hasattr(_sect, "items"):
                continue
            for _pn, _pc in _sect.items():
                if hasattr(_pc, "get") and _pc.get("sw_port_profile") == _profile:
                    _refs.append({"device": _var_file_owner(_p, _inventory_base), "port": str(_pn)})
                    if _with_file:
                        _refs[-1]["file"] = _ros.path.relpath(_p, _inventory_base)
    return _refs

def _subif_owned_by_vrf(_sub_cfg, _vrf):
    # A subinterface may carry another VRF external link; a missing vrf key
    # means the default VRF. Non-mapping configs cannot be verified -> True.
    if not hasattr(_sub_cfg, "get"):
        return True
    return _sub_cfg.get("vrf", "default") == str(_vrf)

def _exit_peer_group(_profile_cfg):
    # Name of the peer group of a BGP profile that holds its fabric-exit peers
    # (fabric_exit: true, or named External); None when the profile has none.
    _pgs = _profile_cfg.get("peer_groups") if hasattr(_profile_cfg, "get") else None
    if not hasattr(_pgs, "items"):
        return None
    for _n, _c in _pgs.items():
        if _n == "External" or (hasattr(_c, "get") and _c.get("fabric_exit", False)):
            return _n
    return None

def _peer_canon(_peer):
    # One spelling per neighbor: an IPv6 address may be written in upper case
    # or uncompressed. Names that are not addresses (unnumbered interfaces)
    # are compared as they are.
    import ipaddress as _ip
    try:
        return str(_ip.ip_address(str(_peer)))
    except ValueError:
        return str(_peer)

def _peer_key(_peers, _peer):
    # The key (or list item) under which peers, a mapping (peer -> settings)
    # or a plain list, holds this neighbor; None when it does not
    if hasattr(_peers, "get") or isinstance(_peers, list):
        _want = _peer_canon(_peer)
        for _k in _peers:
            if _peer_canon(_k) == _want:
                return _k
    return None

def _peer_listed(_peers, _peer):
    return _peer_key(_peers, _peer) is not None

def _bgp_profile_other_users(_inventory_base, _yaml, _profile, _device, _vrf):
    # Everything else that renders a BGP profile, named for whoever edits a
    # peer stored in it: "device/vrf" for a host_vars file, and
    # "group_vars/<file> (VRF <vrf>)" for a group_vars file, whose vrfs reach
    # the hosts of that group and are not one device.
    import os as _ros
    _hv_dir = _ros.path.abspath(_ros.path.join(_inventory_base, "host_vars"))
    _users = []
    for _r in _scan_bgp_profile_refs(_inventory_base, _yaml, _profile, True):
        if _ros.path.dirname(_ros.path.abspath(_r["file"])) != _hv_dir:
            _users.append(_ros.path.relpath(_r["file"], _inventory_base) + " (VRF " + str(_r["vrf"]) + ")")
        elif not (_r["device"] == _device and _r["vrf"] == _vrf):
            _users.append(_r["device"] + "/" + str(_r["vrf"]))
    return sorted(_users)

def _vrf_autodiscovery_active(_host_data, _vrf, _profile_cfg):
    # True when roles/nvue_yaml derives the BGP neighbors of this VRF from its
    # interfaces inside 10.254.0.0/16: the profile has a peer group without a
    # peers key (other than a dynamic-neighbor listen-range group) and such an
    # interface exists. A vrfs.<vrf>.bgp.peers key, even an empty mapping,
    # switches that discovery off.
    import ipaddress as _ip
    _pgs = _profile_cfg.get("peer_groups") if hasattr(_profile_cfg, "get") else None
    if not hasattr(_pgs, "items"):
        return False
    _vrfs = _host_data.get("vrfs") if hasattr(_host_data, "get") else None
    _vc = _vrfs.get(_vrf) if hasattr(_vrfs, "get") else None
    _bgp = _vc.get("bgp") if hasattr(_vc, "get") else None
    _dn = _bgp.get("dynamic_neighbor") if hasattr(_bgp, "get") else None
    _lr = _dn.get("listen_range") if hasattr(_dn, "get") else None
    _dyn = set(str(_v) for _v in _lr.values()) if hasattr(_lr, "values") else set()
    if not any(str(_n) not in _dyn and not (hasattr(_c, "get") and "peers" in _c) for _n, _c in _pgs.items()):
        return False
    _ifs = _host_data.get("interfaces") if hasattr(_host_data, "get") else None
    if not hasattr(_ifs, "items"):
        return False
    _net = _ip.ip_network("10.254.0.0/16")
    for _in, _ic in _ifs.items():
        if not hasattr(_ic, "get") or not _ic.get("ip"):
            continue
        if (_ic.get("vrf") or "default") != str(_vrf):
            continue
        _addrs = _ic.get("ip")
        for _a in (_addrs if isinstance(_addrs, list) else [_addrs]):
            try:
                if _ip.ip_interface(str(_a)).ip in _net:
                    return True
            except ValueError:
                continue
    return False

def _plain_empty(_parent, _key):
    # ruamel writes an emptied mapping or list that still carries a comment
    # (a line above its first entry, a blank line or a comment after the key)
    # as {} / [] at column 0, which no YAML parser reads back. The key stays,
    # as a plain empty value; the comments that stood on it go with the last
    # entry. A flow-style container that starts on the key line is written
    # there whatever it holds, and the comment that ends that line also holds
    # the comment lines after it, which belong to what follows: that one is
    # left as it is.
    _fa = getattr(_parent[_key], "fa", None)
    _own = _parent.ca.items.get(_key) if hasattr(_parent, "ca") else None
    # _own[3]: the lines between the key and a value that starts below them
    if _fa is not None and _fa.flow_style() and not (_own and len(_own) > 3 and _own[3]):
        return
    _parent[_key] = [] if isinstance(_parent[_key], list) else {}
    if hasattr(_parent, "ca"):
        _parent.ca.items.pop(_key, None)

def _find_leak_profiles(_profiles, _leak_from_vrf):
    # Deterministic route-leaking profile selection shared by create_vrf and
    # create_vrf_bulk: tenant = first profile importing FROM _leak_from_vrf;
    # shared candidates = every non-VxLAN_UNDERLAY profile with a from_vrf
    # list that does not include it (callers refuse when ambiguous instead
    # of guessing by exclusion).
    _tenant = None
    _shared = []
    for _pn, _pc in _profiles.items():
        if str(_pn).startswith("VxLAN_UNDERLAY"):
            continue
        if not hasattr(_pc, "get"):
            continue
        _af = _pc.get("ipv4_unicast_af")
        _ri = _af.get("route_import") if hasattr(_af, "get") else None
        _fv = _ri.get("from_vrf") if hasattr(_ri, "get") else None
        if not _fv:
            continue
        if _leak_from_vrf in _fv:
            if _tenant is None:
                _tenant = _pn
        else:
            _shared.append(_pn)
    return _tenant, _shared

def _load_inventory_yaml(_p):
    # Read-only PyYAML load, as in get_vrf_report, that also takes the tags
    # Ansible adds (!vault, !unsafe). The plain safe loader rejects a file
    # with such a value as a whole, which would hide its VRFs from the
    # checks below although the role and the write path read it.
    import yaml as _ryaml
    class _Loader(getattr(_ryaml, "CSafeLoader", _ryaml.SafeLoader)):
        pass
    def _any_tag(_ld, _suffix, _node):
        if isinstance(_node, _ryaml.MappingNode):
            return _ld.construct_mapping(_node, deep=True)
        if isinstance(_node, _ryaml.SequenceNode):
            return _ld.construct_sequence(_node, deep=True)
        return _ld.construct_scalar(_node)
    _Loader.add_multi_constructor("!", _any_tag)
    with open(_p, "r") as _rf:
        return _ryaml.load(_rf, Loader=_Loader) or {}

def _read_inventory_yaml(_yaml, _p, *_names):
    # For a loop over every host file that only reads: the round-trip loader
    # is many times slower. It stays for a file PyYAML rejects, and when one
    # of the _names looked for is another type for PyYAML (NO, 010).
    import yaml as _ryaml
    try:
        if all(isinstance(_ryaml.safe_load(str(_n)), str) for _n in _names):
            return _load_inventory_yaml(_p)
    except Exception:
        pass
    with open(_p, "r") as _rf:
        return _yaml.load(_rf) or {}

def _load_if_named(_yaml, _p, _name):
    # For a loop over every host file that changes the ones with _name: the
    # round-trip loader reads only a file in which the name stands at all.
    # A name with other signs can stand there in quotes, escaped or folded.
    _plain = all(_c.isascii() and _c.isalnum() or _c in "_.-" for _c in str(_name))
    with open(_p, "r") as _rf:
        if _plain and not _names_it(_rf.read(), _name):
            return {}
        _rf.seek(0)
        return _yaml.load(_rf) or {}

# Unreadable group_vars files that _scan_l3vni_conflicts left out because
# Ansible never loads them; create_vrf and create_vrf_bulk name them in a
# warning
_NFA_UNLOADED_VAR_FILES = []

def _inventory_group_names(_inventory_base, _include_commented=False):
    # Groups the INI inventory declares (inventory.ini, else hosts), plus the
    # implicit all and ungrouped. None when that cannot be told for sure (no
    # such file, or a line that is not an INI section header): every
    # group_vars file then counts as one Ansible may load.
    import os as _ros
    for _name in ("inventory.ini", "hosts"):
        _inv = _ros.path.join(_inventory_base, _name)
        if not _ros.path.isfile(_inv):
            continue
        _groups = set()
        _children = False
        try:
            with open(_inv, errors="replace") as _gf:
                for _ln in _gf:
                    _ln = _ln.strip()
                    if not _ln or _ln[0] in "#;":
                        continue
                    if _ln[0] == "[":
                        # A commented header can add a dotted file to the scan.
                        # Keep the stricter parser when excluding an unreadable
                        # file on the grounds that its group is absent.
                        if _include_commented:
                            _ln = _ln.partition("#")[0].rstrip()
                        _sec = _ln[1:-1]
                        _grp, _sep, _kind = _sec.partition(":")
                        if not _ln.endswith("]") or not _grp or len(_grp.split()) != 1 or _grp != _grp.strip() or "[" in _sec or "]" in _sec or _kind not in ("", "children", "vars"):
                            return None
                        _groups.add(_grp)
                        _children = _kind == "children"
                    elif _children:
                        _groups.add(_ln.split()[0])
        except (OSError, ValueError):
            return None
        if not _groups:
            return None
        return _groups | set(["all", "ungrouped"])
    return None

def _inventory_host_name(_word, _decoded=False):
    # The host the first word of a host line of the INI inventory names, as
    # Ansible reads it: leaf1:2222 is the host leaf1 with the SSH port 2222.
    # None for a word that is not one host name as it stands: a host pattern
    # such as leaf[01:04], a word with a quote, a backslash or a # in it,
    # which Ansible reads as a shell does, and a word that ends in a colon,
    # which Ansible refuses (a line of a YAML inventory, leaf1:, is one).
    import re as _rre
    if _word.endswith(":") or "[" in _word or "]" in _word:
        return None
    # shlex has already removed comments and quotes, leaving literal escapes.
    if not _decoded and any(_c in _word for _c in "#" + chr(34) + chr(39) + chr(92)):
        return None
    _port = _rre.fullmatch("([^:]+):[0-9]+", _word)
    return _port.group(1) if _port else _word

def _inventory_range_matches(_pattern, _name):
    # Test the names on disk instead of expanding a whole range of hosts.
    # For adjacent ranges try each possible width of the first number.
    _prefix, _open, _rest = _pattern.partition("[")
    if not _open:
        return _name == _pattern
    if not _name.startswith(_prefix):
        return False
    _bounds, _close, _tail = _rest.partition("]")
    _parts = _bounds.split(":")
    if not _close or len(_parts) not in (2, 3):
        return False
    _first, _last = _parts[0] or "0", _parts[1]
    _step = _parts[2] if len(_parts) == 3 else "1"
    if not (_step[1:] if _step.startswith(("-", "+")) else _step).isdecimal() or not int(_step):
        return False
    _step = int(_step)
    _left = _name[len(_prefix):]
    if _first.isdecimal() and _last.isdecimal():
        _width = len(_first) if _first.startswith("0") else 1
        _numbers = range(int(_first), int(_last) + 1, _step)
        for _end in range(_width, min(len(_left), max(len(_first), len(_last))) + 1):
            _digits = _left[:_end]
            if not _digits.isdecimal():
                break
            _number = int(_digits)
            if (_number in _numbers and str(_number).zfill(_width) == _digits
                    and _inventory_range_matches(_tail, _left[_end:])):
                return True
        return False
    # Ansible ranges go from lowercase a-z to uppercase A-Z.
    from string import ascii_letters as _letters
    return (len(_first) == len(_last) == 1 and bool(_left)
            and _first in _letters and _last in _letters
            and _left[0] in _letters[_letters.index(_first):_letters.index(_last) + 1:_step]
            and _inventory_range_matches(_tail, _left[1:]))

def _inventory_host_names(_inventory_base, _candidates):
    # Which dotted host files are named by the INI inventory. Ansible reads
    # the first word with shell quoting, then takes off an optional SSH port.
    import os as _ros
    import shlex as _shlex
    _names = set()
    for _name in ("inventory.ini", "hosts"):
        _inv = _ros.path.join(_inventory_base, _name)
        if not _ros.path.isfile(_inv):
            continue
        _kind = ""
        try:
            with open(_inv, errors="replace") as _gf:
                for _ln in _gf:
                    _ln = _ln.strip()
                    if not _ln or _ln[0] in "#;":
                        continue
                    _section = _ln.partition("#")[0].strip()
                    if _section.startswith("[") and _section.endswith("]") and _section.count("[") == 1:
                        _kind = _section[1:-1].partition(":")[2]
                    elif _kind == "":
                        try:
                            _words = _shlex.split(_ln, comments=True)
                        except ValueError:
                            continue
                        if not _words:
                            continue
                        _word = _words[0]
                        if "[" not in _word:
                            _names.add(_inventory_host_name(_word, _decoded=True))
                            continue
                        _host, _sep, _port = _word.rpartition(":")
                        if _sep and _port.isdecimal():
                            _word = _host
                        _names.update(_n for _n in _candidates if _inventory_range_matches(_word, _n))
        except (OSError, ValueError):
            pass
        break
    _names.discard(None)
    return _names

_NFA_INI = {}

def _inventory_ini(_inventory_base):
    # The INI inventory, read once for a request: ({host: groups}, [(range of
    # hosts such as leaf[01:04], group)], {group: groups it is a child of},
    # {group: ansible_group_priority}). None when it cannot be read for sure:
    # no such file, a line that is no INI section header, a word that
    # _inventory_host_name cannot read, a priority that is no whole number.
    # A comment can stand behind a header or a host, and in another encoding
    # than UTF-8: Ansible reads that.
    import os as _ros
    import shlex as _shlex
    _inv = next((_p for _p in (_ros.path.join(_inventory_base, _n) for _n in ("inventory.ini", "hosts")) if _ros.path.isfile(_p)), None)
    if _inv in _NFA_INI:
        return _NFA_INI[_inv]
    _NFA_INI[_inv] = None
    if _inv is None:
        return None
    _hosts, _ranges, _parents, _priority = {}, [], {}, {}
    _section, _kind = "ungrouped", ""
    try:
        with open(_inv, errors="replace") as _gf:
            for _ln in _gf:
                _ln = _ln.strip()
                if not _ln or _ln[0] in "#;":
                    continue
                if _ln[0] == "[":
                    _ln = _ln.partition("#")[0].rstrip()
                    _sec = _ln[1:-1]
                    _section, _sep, _kind = _sec.partition(":")
                    if not _ln.endswith("]") or not _section or len(_section.split()) != 1 or "[" in _sec or "]" in _sec or _kind not in ("", "children", "vars"):
                        return None
                elif _kind == "children":
                    _parents.setdefault(_ln.split()[0], set()).add(_section)
                elif _kind == "vars":
                    _key, _eq, _value = _ln.partition("=")
                    if _key.strip() == "ansible_group_priority":
                        _priority[_section] = int(_value.strip().strip(chr(34) + chr(39)))
                elif _kind == "":
                    _word = _ln.split()[0]
                    _quoted = any(_c in _word for _c in "#" + chr(34) + chr(39) + chr(92))
                    if _quoted:
                        _word = _shlex.split(_ln, comments=True)[0]
                    _name = _inventory_host_name(_word, _quoted)
                    if _name is not None:
                        _hosts.setdefault(_name, set()).add(_section)
                    elif "[" in _word:
                        # leaf[01:04], with or without a port behind it
                        _range, _sep, _port = _word.rpartition(":")
                        _ranges.append((_range if _sep and _port.isdecimal() else _word, _section))
                    else:
                        return None
    except (OSError, ValueError):
        return None
    _NFA_INI[_inv] = (_hosts, _ranges, _parents, _priority)
    return _NFA_INI[_inv]

def _inventory_host_groups(_inventory_base, _host):
    # {group: (depth, priority)} of the groups of the INI inventory _host is
    # in, with the groups they are children of and all. The two are what
    # Ansible orders group variables by, in that order: all has depth 0, a
    # group is one deeper than its deepest parent; the priority is the
    # ansible_group_priority of the [group:vars] of the inventory, 1 without
    # one (set in a group_vars file it orders nothing). A host is in
    # ungrouped exactly when it is in no group other than all. None when that
    # cannot be told for sure (_inventory_ini, groups that are children of each
    # other, or a host that is not in it: Ansible can read a second inventory
    # file): the host then counts as a member of every group.
    _ini = _inventory_ini(_inventory_base)
    if _ini is None:
        return None
    _hosts, _ranges, _parents, _priority = _ini
    _member = set(_hosts.get(str(_host), ()))
    _member.update(_section for _range, _section in _ranges if _inventory_range_matches(_range, str(_host)))
    if not _member:
        return None
    # Ansible has a host in ungrouped exactly when it is in no group
    # other than all: one listed under [all] alone is in it, and one
    # listed before the first section is not once a group lists it too
    if _member - set(["all", "ungrouped"]):
        _member.discard("ungrouped")
    elif _member:
        _member.add("ungrouped")
    _todo = list(_member)
    while _todo:
        for _up in _parents.get(_todo.pop(), ()):
            if _up not in _member:
                _member.add(_up)
                _todo.append(_up)
    _member.add("all")
    _depths = {"all": 0}
    def _depth(_group, _below=()):
        if _group in _depths:
            return _depths[_group]
        if _group in _below:
            raise ValueError(_group)
        _ups = [_depth(_up, _below + (_group,)) for _up in _parents.get(_group, ())]
        _depths[_group] = 1 + max(_ups or [0])
        return _depths[_group]
    try:
        return dict((_group, (_depth(_group), _priority.get(_group, 1))) for _group in _member)
    except ValueError:
        return None

_NFA_GROUP_VARS = {}

def _group_vars_by_group(_inventory_base):
    # {group: {variable: (value, file)}} of the group_vars files, read once for
    # a request, as Ansible reads them; one that cannot be read is skipped
    import os as _ros
    _dir = _ros.path.join(_inventory_base, "group_vars")
    if _dir not in _NFA_GROUP_VARS:
        _all = _NFA_GROUP_VARS[_dir] = {}
        for _entry in sorted(_ros.listdir(_dir)) if _ros.path.isdir(_dir) else ():
            _group = _group_var_name(["group_vars", _entry])
            if _group in _all or _entry.startswith(".") or _entry.endswith("~"):
                continue
            _all[_group] = {}
            for _p in _ansible_entity_files(_dir, _group):
                try:
                    _cfg = _load_inventory_yaml(_p)
                except Exception:
                    continue
                for _key in _cfg if hasattr(_cfg, "keys") else ():
                    _all[_group][str(_key)] = (_cfg[_key], _ros.path.relpath(_p, _inventory_base))
    return _NFA_GROUP_VARS[_dir]

def _inherited_vars(_inventory_base, _host):
    # {variable: (value, file, sure)} that a device gets from its groups. Of the
    # groups that set one Ansible takes the deepest, among equals the one with
    # the highest ansible_group_priority and then the last by name. What the file
    # of the device sets goes before it, as a whole. Not sure is a variable of
    # some group when the groups of the device cannot be told.
    _member = _inventory_host_groups(_inventory_base, _host)
    _all = _group_vars_by_group(_inventory_base)
    _vars = {}
    for _group in sorted(_all, key=lambda _g: (_g != "all", _g)) if _member is None else sorted(_member, key=lambda _g: (_member[_g], _g)):
        for _key, (_value, _file) in _all.get(_group, {}).items():
            _vars[_key] = (_value, _file, _member is not None or _group == "all")
    return _vars

def _other_devices(_inventory_base, _known):
    # [(name, variables)] of the devices that have no host_vars/<name>.yaml or
    # .yml: a folder, a file of another kind, or only the variables of groups.
    # The inventory says what a device is, and host_vars/archive/ is none. Ansible
    # reads the other files of its folder too when ansible.cfg names the folder,
    # so a name that stands in one of them counts as well. Where a script or a
    # plugin names the hosts, every name in host_vars counts.
    import os as _ros
    import sys as _rsys
    _rsys.path.insert(0, _ros.environ.get("NFA_DIR", ""))
    try:
        from fabric_inventory import hostnames as _hostnames
    except ModuleNotFoundError:
        from nfa.fabric_inventory import hostnames as _hostnames
    _dir = _ros.path.join(_inventory_base, "host_vars")
    _names = _inventory_host_names(_inventory_base, ()) - set(["localhost"])
    _ini = _inventory_ini(_inventory_base)
    for _range, _group in _ini[1] if _ini else ():
        try:
            _names.update(_hostnames(_range))
        except ValueError:
            continue    # Ansible refuses it as well
    _every, _lists, _words = False, bool(_ini), set()
    _main = "inventory.ini" if _ros.path.isfile(_ros.path.join(_inventory_base, "inventory.ini")) else "hosts"
    for _file in _ros.listdir(_inventory_base) if _ros.path.isdir(_inventory_base) else ():
        _p = _ros.path.join(_inventory_base, _file)
        if (_ini and _file == _main) or _file.startswith(".") or not _ros.path.isfile(_p):
            continue
        try:
            with open(_p, errors="replace") as _rf:
                _text = _rf.read(1000000)
        except OSError:
            _every = True
            continue
        _every = _every or _text.startswith("#!")
        _lists = _lists or _file == _main or any(_ln.startswith("[") and "]" in _ln for _ln in _text.splitlines())
        _text = set("".join(_c if _c.isalnum() or _c in "_.-:[]" else " " for _c in _text).split())
        _lists = _lists or "hosts:" in _text
        _every = _every or "plugin:" in _text
        for _word in _text:
            _words.update((_word.strip(":"), _word.partition(":")[0]))
    _every = _every or not _lists
    _ranges = [_word for _word in _words if "[" in _word]
    for _entry in _ros.listdir(_dir) if _ros.path.isdir(_dir) else ():
        if not _entry.startswith(".") and not _entry.endswith("~"):
            _stem, _ext = _ros.path.splitext(_entry)
            _folder = _ros.path.isdir(_ros.path.join(_dir, _entry))
            _name = _entry if _folder else _stem
            if (_folder or _ext in ("", ".json")) and (
                    _every or _name in _words or any(_inventory_range_matches(_range, _name) for _range in _ranges)):
                _names.add(_name)
    _out = []
    for _name in sorted(_names - set(_known)):
        _vars = {}
        for _p in _ansible_entity_files(_dir, _name):
            try:
                _vars.update(_load_inventory_yaml(_p))
            except Exception:
                continue
        _out.append((_name, _vars))
    return _out

def _host_var(_inventory_base, _device, _host, _key):
    # The value of a variable for a device, from its own file or from its groups;
    # None when that cannot be told
    if hasattr(_host, "keys") and _key in _host:
        return _host.get(_key)
    _value, _file, _sure = _inherited_vars(_inventory_base, _device).get(_key, (None, "", True))
    return _value if _sure else None

def _with_inherited(_inventory_base, _device, _host, *_keys):
    # The variables in the file of a device, and those of _keys that it has from
    # its groups. Its own go before those, as a whole.
    _vars = dict((_key, _host_var(_inventory_base, _device, _host, _key)) for _key in _keys)
    _vars.update(_host if hasattr(_host, "keys") else {})
    return _vars

def _leaks_by_list(_inventory_base, _loaded, _list, _subnet):
    # {device: the file that says so} where the prefix-list _list has the subnet,
    # or is there at all for None. The role lays the lists of policies over those
    # of common_policies, by name, and a device can have either from a group.
    # _loaded is [(file, variables)]; the devices without a file NFA writes are added.
    import os as _ros
    _found = {}
    _files = dict((_ros.path.splitext(_ros.path.basename(_path))[0], (_path, _host)) for _path, _host in _loaded)
    for _device, _host in _other_devices(_inventory_base, _files):
        _files[_device] = (_ros.path.join(_inventory_base, "host_vars", _device), _host)
    for _device, (_path, _host) in _files.items():
        for _key in ("policies", "common_policies"):
            _policies = _host_var(_inventory_base, _device, _host, _key)
            _lists = _policies.get("prefix_list") if hasattr(_policies, "get") else None
            if not hasattr(_lists, "get") or _list not in _lists:
                continue
            if _subnet is None or hasattr(_lists[_list], "values") and any(hasattr(_e, "get") and _e.get("match") == _subnet for _e in _lists[_list].values()):
                _found[_device] = _ros.path.relpath(_path, _inventory_base) if hasattr(_host, "keys") and _key in _host else _inherited_vars(_inventory_base, _device)[_key][1]
            break
    return _found

def _vrf_name_taken(_inventory_base, _device, _host, _vrf):
    # Why a device cannot have a VRF of this name, else None. A bond has a name
    # of its own choice (_v_interface_vrf knows the others).
    for _key in ("bonds", "interfaces"):
        _ports = _host_var(_inventory_base, _device, _host, _key)
        if hasattr(_ports, "keys") and str(_vrf) in _ports:
            return "{} has an interface with the name {} already; choose another name for the VRF".format(_device, _vrf)
    return None

def _not_the_file_of_ansible(_inventory_base, _device, _key, _verb="Add"):
    # Why NFA does not write _key to the file of a device: Ansible reads another
    # one. None when it is the one that Ansible reads.
    import os as _ros
    # Of these Ansible reads the first that is there, and nothing of the others
    _files = [_device + _ext for _ext in ("", ".yml", ".yaml", ".json") if _ros.path.exists(_ros.path.join(_inventory_base, "host_vars", _device + _ext))]
    _ours = _device + (".yml" if _device + ".yml" in _files and _device + ".yaml" not in _files else ".yaml")
    if not _files or _files[0] == _ours:
        return None
    return "Ansible reads the variables of {0} from host_vars/{1}, and NFA would write to host_vars/{2}, {3}. {5} {4} there, in Fabric Editor".format(
        _device, _files[0] + ("/" if _ros.path.isdir(_ros.path.join(_inventory_base, "host_vars", _files[0])) else ""), _ours,
        "which would hide them" if _files[0].endswith(".json") else "which it does not read beside that", _key, _verb)

def _inherited_problem(_inventory_base, _device, _host, _key):
    # Why _key cannot be added to the file of a device that has it from a group:
    # it would replace that of the group as a whole. None when there is nothing
    # to lose. A device whose groups cannot be told may be in each of them.
    _taken = _not_the_file_of_ansible(_inventory_base, _device, _key)
    if _taken:
        return _taken
    if hasattr(_host, "keys") and _key in _host:
        return None
    _value, _file, _sure = _inherited_vars(_inventory_base, _device).get(_key, (None, "", True))
    if not _value or not hasattr(_value, "__iter__") or isinstance(_value, str) and "{{" not in _value:
        return None
    # What an expression ({{ ... }}) gives is not known here
    _gone = [] if isinstance(_value, str) else [_v.get("vrf", "one entry") if hasattr(_v, "get") else _v for _v in _value]
    return ("{} {} its {} from {}. {} in its own file would replace that as a whole{}. "
            "Add it to {}, or copy {} from there to host_vars/{} first").format(
        _device, "has" if _sure else "may have", _key, _file, _key,
        _gone and ", and {} would be gone from the device".format(_ref_summary(_gone, 4, ", ")) or "", _file, _key, _device)

def _host_file_data(_yaml, _file, _device, _key, _verb="Add"):
    # What stands in the file of a device, nothing for one of the inventory that
    # has none yet: the first save begins it. An error where Ansible does not
    # read what is saved there. Needs NFA_VALIDATORS_DEF.
    import os as _ros
    _taken = _not_the_file_of_ansible(_ros.path.dirname(_ros.path.dirname(_file)), _device, _key, _verb)
    if _taken:
        raise ValueError(_taken + ". Nothing was changed")
    if _ros.path.exists(_file):
        with open(_file, "r") as _rf:
            return _yaml.load(_rf) or {}
    if _v_unknown_devices([_device]):
        raise ValueError("Unknown device: {}".format(_device))
    return {}

def _new_host_mapping(_inventory_base, _device, _host, _key):
    # _key in the file of a device, empty when it has none; an error where that
    # would hide what its groups set, or where Ansible does not read the file.
    # Needs NFA_VALIDATORS_DEF.
    _taken = _inherited_problem(_inventory_base, _device, _host, _key)
    if _taken:
        raise ValueError(_taken + ". Nothing was changed")
    if _key not in _host:
        _yaml_set(_host, _key, {})
    import os as _ros
    _ros.makedirs(_ros.path.join(_inventory_base, "host_vars"), exist_ok=True)

def _group_var_name(_parts):
    import os as _ros
    _stem, _suffix = _ros.path.splitext(_parts[1])
    return _stem if len(_parts) == 2 and _suffix in (".yml", ".yaml", ".json") else _parts[1]

def _var_file_never_loaded(_rel, _groups):
    # True for a group_vars file of a group the inventory does not declare:
    # Ansible never loads it, so what it holds reaches no device. _rel is the
    # path below the inventory directory, _groups the result of
    # _inventory_group_names. A host_vars file always counts as loaded.
    import os as _ros
    if _groups is None:
        return False
    _parts = _rel.split(_ros.sep)
    if len(_parts) < 2 or _parts[0] != "group_vars":
        return False
    return _group_var_name(_parts) not in _groups

def _closed_vault(_p):
    # ansible-vault makes a file that only its owner may read, for passwords.
    # vlan_profiles.yaml has the VLANs of the L3VNIs: closed, it is missed
    import os as _ros
    return not _ros.access(_p, _ros.R_OK) and _ros.path.basename(_p) != "vlan_profiles.yaml"

def _scan_l3vni_conflicts(_inventory_base, _vrf_name, _l3vni):
    # A VRF has one L3VNI in the whole inventory (host_vars and group_vars)
    # and no two VRFs share one. Returns (_dup, _mismatch, _unread): _dup maps
    # every other VRF that uses _l3vni to where it is defined, _mismatch maps
    # every other L3VNI of _vrf_name to where it is defined, _unread lists the
    # files that could not be read, whose VRFs are therefore unknown.
    import os as _ros
    _dup = {}
    _mismatch = {}
    _unread = []
    _groups = _inventory_group_names(_inventory_base)
    _hv_dir = _ros.path.join(_inventory_base, "host_vars")
    _device_files = set(_iter_inventory_var_files(_inventory_base, _include_group_vars=False))
    for _p in _iter_inventory_var_files(_inventory_base):
        # A host_vars file stands for its device. Any other file is named by
        # its path: its stem would read like a device that does not exist.
        _rel = _ros.path.relpath(_p, _inventory_base)
        _own = _ros.path.dirname(_rel) == "host_vars"
        _dev = _var_file_owner(_p, _inventory_base) if _own else _rel
        # Of the files of one host Ansible loads only the first that is there
        # (_ansible_entity_files): leaf1.json next to leaf1.yaml reaches no
        # device, so what it holds takes no L3VNI. The file NFA edits for the
        # device counts either way: it is what the pages show for it.
        if _own and _p not in _device_files and _p not in _ansible_entity_files(_hv_dir, _dev):
            continue
        try:
            _cfg = _load_inventory_yaml(_p)
        except Exception:
            if _var_file_never_loaded(_rel, _groups):
                _NFA_UNLOADED_VAR_FILES.append(_rel)
            elif _p in _device_files or not _closed_vault(_p):
                _unread.append(_rel)
            # Closed and of no device: a vault as a rule, and _not_written_note names it
            continue
        _vrfs = _cfg.get("vrfs") if hasattr(_cfg, "get") else None
        if not hasattr(_vrfs, "items"):
            continue
        for _vn, _vc in _vrfs.items():
            if not hasattr(_vc, "get") or _vc.get("l3vni") is None:
                continue
            _vni = str(_vc.get("l3vni")).strip()
            if str(_vn) == str(_vrf_name):
                if _vni != str(_l3vni):
                    _mismatch.setdefault(_vni, []).append(_dev)
            elif _vni == str(_l3vni):
                _dup.setdefault(str(_vn), []).append(_dev)
    return _dup, _mismatch, _unread

def _fmt_devices(_devs, _max=5):
    _devs = sorted(set(str(_d) for _d in _devs))
    _more = len(_devs) - _max
    return ", ".join(_devs[:_max]) + (" (+{} more)".format(_more) if _more > 0 else "")

def _l3vni_conflict_error(_inventory_base, _vrf_name, _l3vni):
    # Error text for create_vrf and create_vrf_bulk, None when there is no conflict
    _dup, _mismatch, _unread = _scan_l3vni_conflicts(_inventory_base, _vrf_name, _l3vni)
    if _mismatch:
        _vni = sorted(_mismatch)[0]
        return "VRF {} already exists with L3VNI {} on {}; use that L3VNI, or assign the existing VRF to the device instead".format(_vrf_name, _vni, _fmt_devices(_mismatch[_vni]))
    if _dup:
        _other = sorted(_dup)[0]
        return "L3VNI {} is already used by VRF {} on {}; each VRF needs its own L3VNI".format(_l3vni, _other, _fmt_devices(_dup[_other]))
    import os as _ros
    _closed = [_f for _f in _unread if not _ros.access(_ros.path.join(_inventory_base, _f), _ros.R_OK)]
    if _closed:
        return "Cannot check that L3VNI {} is free: the web server may not read {}. Give it read access first".format(_l3vni, _fmt_devices(_closed))
    if _unread:
        # A file that was not checked may hold the conflict
        return "Cannot check that L3VNI {} is free: {} could not be read as YAML; fix the file first".format(_l3vni, _fmt_devices(_unread))
    return None

def _vlan_vni_owners(_inventory_base):
    # Who has which number, each a map of the number to its owner: the VLANs for
    # servers, their L2VNIs, the VLANs of the L3VNIs, the L3VNIs. A VNI is an
    # L2VNI or an L3VNI, and the VLAN of an L3VNI is none for servers. The VLAN
    # counts for a VRF that a device has, in its own file or in those of the
    # groups: deleting a VRF leaves its entry in the vxlan_int of a group. A
    # file that cannot be read is skipped.
    import os as _ros
    _l2_vlans, _l2_vnis, _l3_vlans, _l3_vnis, _read = {}, {}, {}, {}, {}
    for _p in _iter_inventory_var_files(_inventory_base):
        try:
            _cfg = _load_inventory_yaml(_p)
        except Exception:
            continue
        if not hasattr(_cfg, "get"):
            continue
        for _key in ("vlan_profiles", "vlan_unique"):
            _sets = _cfg.get(_key)
            for _set, _content in (_sets.items() if hasattr(_sets, "items") else ()):
                _vlans = _content.get("vlans") if hasattr(_content, "get") else None
                for _vid, _vc in (_vlans.items() if hasattr(_vlans, "items") else ()):
                    _l2_vlans.setdefault(str(_vid), str(_set))
                    if hasattr(_vc, "get") and _vc.get("l2vni") is not None:
                        _l2_vnis.setdefault(str(_vc.get("l2vni")).strip(), str(_vid))
        _owner = _var_file_owner(_p, _inventory_base) if _ros.path.relpath(_p, _inventory_base).startswith("host_vars") else None
        for _key in ("vrfs", "vxlan_int"):
            if hasattr(_cfg.get(_key), "items"):
                _read.setdefault(_owner, {}).setdefault(_key, []).extend(_cfg.get(_key).items())
    _group = _read.get(None, {})
    for _own in _read.values():
        _vrfs, _map = (_own.get(_key, _group.get(_key, [])) for _key in ("vrfs", "vxlan_int"))
        _vrfs = dict((str(_vrf), _vc if hasattr(_vc, "get") else {}) for _vrf, _vc in _vrfs)
        for _vrf, _vc in _vrfs.items():
            if _vc.get("l3vni") is not None:
                _l3_vnis.setdefault(str(_vc.get("l3vni")).strip(), _vrf)
        for _vrf, _vlan in [(_vrf, _vc.get("vxlan_int")) for _vrf, _vc in _vrfs.items()] + _map:
            if _vlan is not None and str(_vrf) in _vrfs:
                _l3_vlans.setdefault(str(_vlan).strip(), str(_vrf))
    return _l2_vlans, _l2_vnis, _l3_vlans, _l3_vnis

def _server_vlan_error(_owners, _vlan_id, _l2vni):
    # Why a new VLAN for servers cannot have these numbers, or None. A VLAN ID
    # belongs to a switch: for one that is known _vc_assign_problems says it
    if str(_vlan_id) in _owners[2]:
        return ("VLAN {} is the VLAN of the L3VNI of VRF {}; servers need another VLAN ID. For a device without "
                "that VRF, create it in Fabric Config with the device selected").format(_vlan_id, _owners[2][str(_vlan_id)])
    if str(_l2vni) in _owners[3]:
        return "VNI {} is the L3VNI of VRF {}; pick another L2VNI".format(_l2vni, _owners[3][str(_l2vni)])
    return None

def _l3vni_vlan_note(_owners, _ids):
    # For VLANs created for one device: which devices cannot get them, or ""
    _used = ["VLAN {} (VRF {})".format(_id, _owners[2][str(_id)]) for _id in _ids if str(_id) in _owners[2]]
    return "On other devices the L3VNI of a VRF uses {}; they cannot get this profile".format(_ref_summary(_used, 8, ", ")) if _used else ""

def _vrf_number_error(_owners, _l3vni, _vlan, _group_vlan=None):
    # Why a new VRF cannot have these numbers, or None. Without a VLAN it gets
    # the one that the vxlan_int mapping of the groups has for its name.
    _from = "" if _vlan is not None else " It comes from vxlan_int in group_vars; enter another one."
    _vlan = _group_vlan if _vlan is None else _vlan
    if _vlan is not None and str(_vlan) in _owners[0]:
        return "VLAN {} is a VLAN for servers (profile {}); the L3VNI of a VRF needs a VLAN of its own.{}".format(_vlan, _owners[0][str(_vlan)], _from).rstrip(".")
    if str(_l3vni) in _owners[1]:
        return "VNI {} is the L2VNI of VLAN {}; pick another L3VNI".format(_l3vni, _owners[1][str(_l3vni)])
    return None

def _device_vlan_ids(_inventory_base, _yaml, _host, _device):
    # The VLANs for servers of a device: those of its VLAN profiles, or of
    # those of its groups, and its own
    _profiles = _load_group_all(_inventory_base, _yaml, "vlan_profiles.yaml", "vlan_profiles")
    _names = _host_var(_inventory_base, _device, _host, "vlan_templates")
    _unique = _host.get("vlan_unique")
    _defined = set()
    for _set in [_profiles.get(_t) for _t in _names] if isinstance(_names, list) else []:
        _defined |= _profile_vlan_ids(_set)
    for _set in _unique.values() if hasattr(_unique, "values") else ():
        _defined |= _profile_vlan_ids(_set)
    return _defined

def _load_group_vxlan_int(_inventory_base):
    # Group-level VRF to L3VNI VLAN mappings (top-level vxlan_int). Any
    # group_vars file can carry one, and for a host Ansible lets a single one
    # win as a whole. NFA resolves neither group membership nor group
    # precedence, so the VLAN of a VRF is known only when every mapping that
    # may apply names the same one. Returns (_agreed, _unsure): VRF to VLAN,
    # and the VRFs whose VLAN depends on which mapping wins.
    import os as _ros
    _group_dir = _ros.path.join(_inventory_base, "group_vars")
    _maps = []
    _for_all = False
    _groups = _inventory_group_names(_inventory_base)
    for _p in _iter_inventory_var_files(_inventory_base):
        _rel = _ros.path.relpath(_p, _group_dir)
        if _rel.startswith(_ros.pardir):
            continue
        try:
            _cfg = _load_inventory_yaml(_p)
        except Exception:
            # No host gets a mapping from a file Ansible never loads. A closed
            # one is a vault as a rule, and _not_written_note names it
            if _closed_vault(_p) or _var_file_never_loaded(_ros.path.relpath(_p, _inventory_base), _groups):
                continue
            raise
        _map = _cfg.get("vxlan_int") if hasattr(_cfg, "get") else None
        if hasattr(_map, "items"):
            _maps.append(dict((str(_k), _v) for _k, _v in _map.items()))
            _for_all = _for_all or _rel.split(_ros.sep)[0] in ("all", "all.yaml", "all.yml")
    if _maps and not _for_all:
        # No mapping reaches every host, so none at all may apply to one
        _maps.append({})
    _agreed = {}
    _unsure = set()
    for _map in _maps:
        for _name, _gvlan in _map.items():
            if len(set(str(_m.get(_name)) for _m in _maps)) > 1:
                _unsure.add(_name)
            elif _gvlan is not None:
                _agreed[_name] = _gvlan
    return _agreed, _unsure

def _device_vxlan_int(_inventory_base, _device, _group):
    # _group, the result of _load_group_vxlan_int, for one device: the mapping
    # that it gets, where its groups can be told
    _value, _file, _sure = _inherited_vars(_inventory_base, _device).get(
        "vxlan_int", (None, "", _inventory_host_groups(_inventory_base, _device) is not None))
    if _group is None or not _sure:
        return _group
    return dict((str(_k), _v) for _k, _v in (_value.items() if hasattr(_value, "items") else ())), set()

def _pin_l3vni_vlan(_host_data, _group, _vrf_name, _vlan, _or_else=", or create the VRF without a VLAN"):
    # The role renders the L3VNI VLAN of a VRF only from the top-level
    # vxlan_int mapping, so that is where the VLAN of a new VRF is recorded.
    # _group is the result of _load_group_vxlan_int, _vlan is None when the
    # form was left empty. Returns an error text, and leaves the host data
    # alone, when the mapping cannot be written safely. _or_else closes the
    # advice of that text: what the caller can do instead differs between
    # Create and Assign. Needs NFA_VALIDATORS_DEF (_yaml_set, _yaml_del).
    _agreed, _unsure = _group
    _host_vrfs = _host_data.get("vrfs")
    _present = set(str(_k) for _k in _host_vrfs) if hasattr(_host_vrfs, "keys") else set()
    _host_map = _host_data.get("vxlan_int")
    _what = "VLAN {}".format(_vlan)
    if _vlan is None:
        # Nothing asked for: the VRF takes what the group mapping gives it.
        # A host with a mapping of its own never sees the group one, so the
        # group entry is copied there and one request renders the same VLAN
        # on all its devices. Without a group entry, an entry left behind by
        # an earlier VRF of this name is removed instead of coming back.
        if "vxlan_int" not in _host_data:
            return None
        _vlan = _agreed.get(str(_vrf_name))
        if _vlan is None:
            if hasattr(_host_map, "pop"):
                _host_map.pop(_vrf_name, None)
                if not len(_host_map):
                    # ruamel writes an emptied block mapping as {} on a line
                    # of its own behind the comments it carried: ruamel 0.17
                    # at column 0, and that file does not parse. _yaml_keep
                    # writes a plain empty mapping next to the key, which
                    # still hides the group mapping, with those comment
                    # lines behind it.
                    _yaml_keep(_host_data, "vxlan_int", [])
            return None
        _what = "VLAN {} of the group vxlan_int mapping".format(_vlan)
    if not hasattr(_host_map, "items"):
        _host_map = {}
        if "vxlan_int" not in _host_data:
            # A host-level mapping replaces the group-level one as a whole:
            # carry over the group entries of the VRFs this host has, so
            # they keep rendering. That needs their VLAN to be known.
            _open = sorted(_present & _unsure)
            if _open:
                _who = ("VRF {} has" if len(_open) == 1 else "VRFs {} have").format(", ".join(_open))
                return "Cannot tell which L3VNI VLAN {} on this device: the vxlan_int mappings in group_vars differ or apply to some groups only, and a vxlan_int mapping on the device would replace them. Add vxlan_int to the host_vars of the device by hand first{}".format(_who, _or_else)
            for _gv, _gvlan in _agreed.items():
                if _gv in _present:
                    _host_map[_gv] = _gvlan
    # The role renders the mapping only for the VRFs the device has, so only
    # those can clash. Delete and unassign leave an entry written by hand
    # behind: such an entry with the wanted VLAN is dropped, as it would
    # clash the day that VRF comes back.
    _same = [_k for _k, _v in _host_map.items() if str(_k) != str(_vrf_name) and str(_v) == str(_vlan)]
    _clash = sorted(str(_k) for _k in _same if str(_k) in _present)
    if _clash:
        return "{} is already the L3VNI VLAN of VRF {}".format(_what, ", ".join(_clash))
    # _yaml_del and _yaml_set keep the comment lines that follow the mapping
    # behind it
    for _k in _same:
        _yaml_del(_host_map, _k)
    _yaml_set(_host_map, _vrf_name, _vlan)
    _yaml_set(_host_data, "vxlan_int", _host_map)
    return None

def _load_group_all(_inventory_base, _yaml, _fname, _key):
    # The _key mapping of one group_vars/all file. A missing or unreadable
    # file counts as empty, so a guard built on it refuses only on what it
    # can read.
    import os as _ros
    try:
        with open(_ros.path.join(_inventory_base, "group_vars", "all", _fname), "r") as _rf:
            _data = _yaml.load(_rf) or {}
    except Exception:
        return {}
    _val = _data.get(_key) if hasattr(_data, "get") else None
    return _val if hasattr(_val, "get") else {}

def _defined_elsewhere(_file, _key):
    # [(file, value)] of the group_vars files that set _key, for a project in
    # which the file of NFA is not there; no value from one that is no YAML. Not
    # those that Ansible never loads, nor those that the web server may not read:
    # ansible-vault makes its files like that, and they hold passwords.
    import os as _ros
    _dir = _ros.path.dirname(_ros.path.dirname(_file))
    _groups = _inventory_group_names(_ros.path.dirname(_dir))
    _found = []
    for _p in _ansible_var_files(_dir, True):
        _rel = _ros.path.relpath(_p, _ros.path.dirname(_dir))
        if (_var_file_never_loaded(_rel, _groups) or _p not in _ansible_entity_files(_dir, _group_var_name(_rel.split(_ros.sep)))
                or not _ros.access(_p, _ros.R_OK)):
            continue
        try:
            _cfg = _load_inventory_yaml(_p)
            if _key in _cfg:
                _found.append((_p, _cfg[_key]))
        except Exception:
            _found.append((_p, None))
    return _found

def _begin_problem(_file, _key):
    # Why NFA cannot begin its file of _key in group_vars/all, None when it can:
    # the new file would hide something. Beside a folder group_vars/all Ansible
    # does not read all.yml, and of two files that set _key it takes one as a whole.
    import os as _ros
    _dir = _ros.path.dirname(_file)
    _groups = _ros.path.dirname(_dir)
    if not _ros.path.isdir(_dir):
        for _p in _ansible_entity_files(_groups, "all"):
            # Fabric Editor makes the folder with the new name, but not where a file is called like it
            _name = _ros.path.basename(_p)
            return ("This project has its variables in group_vars/{}, which Ansible does not read any more once there is a folder "
                    "group_vars/all, where the {} belong. {} first").format(
                _name, _key, "Make that folder on the server and move the file into it" if _name == "all" else
                "Rename the file to all/{} in Fabric Editor".format(_name))
    for _p, _value in _defined_elsewhere(_file, _key):
        _rel = _ros.path.relpath(_p, _groups)
        if _value is None:
            return "group_vars/{} is empty under {}, or no valid YAML. Correct it first, in Fabric Editor".format(_rel, _key)
        return ("The {} of this project stand in group_vars/{}, and NFA reads and writes those of group_vars/all/{} only. "
                "Move them there first, in Fabric Editor").format(_key, _rel, _ros.path.basename(_file))
    return None

def _kept_elsewhere(_file, _key):
    # For a page whose list is empty because NFA has no file of _key: where this
    # project keeps them, "" when it has none yet
    import os as _ros
    try:
        if not _ros.path.exists(_file) and _defined_elsewhere(_file, _key):
            return _begin_problem(_file, _key).replace(" first", "") + "."
    except OSError:
        pass
    return ""

def _begin_file(_file, _key):
    # The folder for the first entry of a file in group_vars/all, or an error
    import os as _ros
    _problem = _begin_problem(_file, _key)
    if _problem:
        raise ValueError(_problem + ". Nothing was saved")
    _ros.makedirs(_ros.path.dirname(_file), exist_ok=True)

def _profile_missing(_bgp_file, _yaml, _name):
    # Why a VRF cannot have the BGP profile _name, None when it can. Without the
    # file the profiles can stand in another group_vars file, or nowhere yet.
    import os as _ros
    _quoted = chr(39) + str(_name) + chr(39)
    if _ros.path.exists(_bgp_file):
        with open(_bgp_file, "r") as _rf:
            _cfg = _yaml.load(_rf) or {}
        _known = _cfg.get("bgp_profiles") if hasattr(_cfg, "get") else None
        if isinstance(_name, str) and hasattr(_known, "get") and _name in _known:
            return None
        return "BGP profile " + _quoted + " is not defined in bgp_profiles.yaml"
    _others = _defined_elsewhere(_bgp_file, "bgp_profiles")
    if not _others:
        return "BGP profile " + _quoted + " is not defined: this project has no BGP profiles yet. Create one in VRF Report, under BGP Profiles, first"
    if any(not hasattr(_known, "keys") or _name in _known for _p, _known in _others):
        return None
    _base = _ros.path.dirname(_ros.path.dirname(_ros.path.dirname(_bgp_file)))
    return "BGP profile " + _quoted + " is not defined in " + _ref_summary([_ros.path.relpath(_p, _base) for _p, _known in _others], 3, ", ")

def _ref_summary(_items, _limit=8, _sep="; "):
    # Join labels for one error line; a long list ends in "and N more"
    _items = [str(_i) for _i in _items]
    if len(_items) <= _limit:
        return _sep.join(_items)
    return _sep.join(_items[:_limit]) + " and " + str(len(_items) - _limit) + " more"

def _scan_vrf_refs(_inventory_base, _yaml, _vrf, _device=None):
    # What still names _vrf in every host_vars file that DEFINES it (all
    # hosts, or only _device), as {device, ref}. The sites are those of the
    # role preflight "check VRF references against the host vrfs":
    # interface/bond/sub-interface vrf, vlan_unique and vlan_templates SVIs,
    # dhcp_relay/dhcp_relay6 and dns/ntp/syslog/snmp. Taking the VRF away
    # from such a host makes that preflight fail its generate/diff/deploy.
    # dhcp_server is included too: it renders only inside its VRF, so the
    # entry would silently stop rendering. So are tacacs, the telemetry
    # export, the MLAG keepalive and ssh_vrf: the role renders their VRF name
    # with no preflight at all, so the switch would be handed a VRF it no
    # longer has. A host that names the VRF without defining it is already in
    # that state and is not reported. default and mgmt exist on every switch,
    # so they never dangle.
    # What a group_vars file sets for the services is in effect on a host of
    # that group whose own file does not set the same variable: these are
    # reported with the group file they come from.
    import os as _ros
    _vrf = str(_vrf)
    if _vrf in ("default", "mgmt"):
        return []
    def _is(_c, _key="vrf"):
        return hasattr(_c, "get") and _c.get(_key) is not None and str(_c.get(_key)) == _vrf
    def _services(_cfg):
        # (variable, where it names the VRF) for the variables a group sets too
        _out = []
        for _key in ("dhcp_relay", "dhcp_relay6", "dhcp_server"):
            _rl = _cfg.get(_key)
            if isinstance(_rl, list):
                for _i, _r in enumerate(_rl):
                    if _is(_r):
                        _out.append((_key, _key + "[" + str(_i) + "]"))
        for _key in ("dns", "ntp", "syslog", "snmp"):
            if _is(_cfg.get(_key)):
                _out.append((_key, _key + ".vrf"))
        _ss = _cfg.get("syslog")
        _ss = _ss.get("servers") if hasattr(_ss, "get") else None
        if hasattr(_ss, "items"):
            for _sn, _sc in _ss.items():
                if _is(_sc):
                    _out.append(("syslog", "syslog.servers." + str(_sn) + ".vrf"))
        if _is(_cfg.get("tacacs")):
            _out.append(("tacacs", "tacacs.vrf"))
        _te = _cfg.get("telemetry")
        _te = _te.get("export") if hasattr(_te, "get") else None
        if _is(_te):
            _out.append(("telemetry", "telemetry.export.vrf"))
        if hasattr(_te, "get") and _is(_te.get("ipfix")):
            _out.append(("telemetry", "telemetry.export.ipfix.vrf"))
        if _is(_cfg.get("mlag"), "keepalive_vrf"):
            _out.append(("mlag", "mlag.keepalive_vrf"))
        if _is(_cfg, "ssh_vrf"):
            _out.append(("ssh_vrf", "ssh_vrf"))
        return _out
    _profiles = _load_group_all(_inventory_base, _yaml, "vlan_profiles.yaml", "vlan_profiles")
    # (group, file, variable, where): what the group files name the VRF in
    _inherited = []
    # variable -> the groups whose files set it, to whatever value: of the
    # groups of a host that set a variable, one is in effect
    _defines = {}
    _service_vars = ("dhcp_relay", "dhcp_relay6", "dhcp_server", "dns", "ntp", "syslog", "snmp",
                     "tacacs", "telemetry", "mlag", "ssh_vrf")
    _declared = _inventory_group_names(_inventory_base)
    _group_dir = _ros.path.join(_inventory_base, "group_vars")
    _host_files = set(_iter_inventory_var_files(_inventory_base, _include_group_vars=False))
    _group_names = set()
    for _p in _iter_inventory_var_files(_inventory_base):
        _rel = _ros.path.relpath(_p, _inventory_base)
        _parts = _rel.split(_ros.sep)
        if _p in _host_files or _parts[0] != "group_vars" or len(_parts) < 2:
            continue
        if _var_file_never_loaded(_rel, _declared):
            continue
        _group_names.add(_group_var_name(_parts))
    for _group in sorted(_group_names):
        # variable -> (file, where it names the VRF) of the last file Ansible
        # loads for the group that sets it: that one is in effect, whole
        _last = {}
        for _p in _ansible_entity_files(_group_dir, _group):
            try:
                with open(_p, "r") as _rf:
                    _text = _rf.read()
                # most group files are large profile files that set none of them
                _gcfg = _load_inventory_yaml(_p) if any(_v in _text for _v in _service_vars) else None
            except Exception:
                continue
            if not hasattr(_gcfg, "get"):
                continue
            for _v in _service_vars:
                if _v in _gcfg:
                    _last[_v] = (_ros.path.relpath(_p, _inventory_base), [])
            for _var, _where in _services(_gcfg):
                _last[_var][1].append(_where)
        for _var in sorted(_last):
            _defines.setdefault(_var, set()).add(_group)
            for _where in _last[_var][1]:
                _inherited.append((_group, _last[_var][0], _var, _where))
    _refs = []
    for _p in sorted(_iter_inventory_var_files(_inventory_base, _include_group_vars=False)):
        _dev = _ros.path.basename(_p).rsplit(".", 1)[0]
        if _device is not None and _dev != str(_device):
            continue
        # Nothing read here is written back: the PyYAML load is many times
        # faster than the round-trip one, which is the fallback for a file
        # PyYAML rejects.
        try:
            try:
                _cfg = _load_inventory_yaml(_p)
            except Exception:
                with open(_p, "r") as _rf:
                    _cfg = _yaml.load(_rf) or {}
        except Exception:
            continue
        _vrfs = _cfg.get("vrfs") if hasattr(_cfg, "get") else None
        if not hasattr(_vrfs, "keys") or _vrf not in [str(_k) for _k in _vrfs.keys()]:
            continue
        _found = []
        for _scope, _key in (("interface", "interfaces"), ("bond", "bonds")):
            _sect = _cfg.get(_key)
            if not hasattr(_sect, "items"):
                continue
            for _pn, _pc in _sect.items():
                if not hasattr(_pc, "get"):
                    continue
                if _is(_pc):
                    _found.append(_scope + " " + str(_pn))
                _subs = _pc.get("subinterfaces")
                if hasattr(_subs, "items"):
                    for _vid, _sub in _subs.items():
                        if _is(_sub):
                            _found.append(_scope + " " + str(_pn) + "." + str(_vid))
        _vu = _cfg.get("vlan_unique")
        if hasattr(_vu, "items"):
            for _gn, _grp in _vu.items():
                _vl = _grp.get("vlans") if hasattr(_grp, "get") else None
                if hasattr(_vl, "items"):
                    for _vid, _vc in _vl.items():
                        if _is(_vc):
                            _found.append("vlan_unique." + str(_gn) + " VLAN " + str(_vid))
        _tpl = _cfg.get("vlan_templates")
        if isinstance(_tpl, list):
            for _tn in _tpl:
                _prof = _profiles.get(_tn) if isinstance(_tn, (str, int)) else None
                _vl = _prof.get("vlans") if hasattr(_prof, "get") else None
                if hasattr(_vl, "items"):
                    for _vid, _vc in _vl.items():
                        if _is(_vc):
                            _found.append("vlan_profiles." + str(_tn) + " VLAN " + str(_vid))
        _found += [_where for _var, _where in _services(_cfg)]
        if _inherited:
            _member = _inventory_host_groups(_inventory_base, _dev)
            for _var in sorted(set(_i[2] for _i in _inherited)):
                # The variable of the host file is the one in effect, whole
                if _var in _cfg:
                    continue
                _setting = [_g for _g in _defines.get(_var, ()) if _member is None or _g in _member]
                if _member is not None and _setting:
                    # Of the groups of the host that set the variable Ansible
                    # takes the deepest, among equals the one with the
                    # highest ansible_group_priority and then the last by
                    # name: a group that sets it over all is the one in effect
                    _setting = [max(_setting, key=lambda _g: (_member[_g], _g))]
                for _group, _rel, _v, _where in _inherited:
                    if _v == _var and _group in _setting:
                        _found.append(_where + " (" + _rel + ")")
        for _f in _found:
            _refs.append({"device": _dev, "ref": _f})
    return _refs

def _profile_vlan_ids(_profile):
    # VLAN ids under the vlans mapping of a VLAN profile or vlan_unique group
    _ids = set()
    _vl = _profile.get("vlans") if hasattr(_profile, "get") else None
    if hasattr(_vl, "keys"):
        for _vid in _vl.keys():
            # NVUE takes a range as the key as well, 601-610
            _first, _sep, _last = str(_vid).partition("-")
            try:
                _ids.add(int(_first))
                _ids.update(range(int(_first), min(int(_last or _first), 4095) + 1))
            except (TypeError, ValueError):
                pass
    return _ids

def _vlans_orphaned_by_unassign(_cfg, _vlan_profiles, _template, _all=False):
    # VLAN ids of _template that nothing else would still define on this host
    # once ONE occurrence of it (every occurrence with _all, as delete-vlan
    # removes them) leaves vlan_templates: vlan_unique groups and the
    # remaining templates keep an id alive.
    if not hasattr(_cfg, "get") or not hasattr(_vlan_profiles, "get"):
        return set()
    _gone = _profile_vlan_ids(_vlan_profiles.get(_template))
    _kept = set()
    _vu = _cfg.get("vlan_unique")
    if hasattr(_vu, "values"):
        for _gc in _vu.values():
            _kept |= _profile_vlan_ids(_gc)
    _vt = _cfg.get("vlan_templates")
    _rest = list(_vt) if isinstance(_vt, list) else []
    if _all:
        _rest = [_tn for _tn in _rest if _tn != _template]
    elif _template in _rest:
        _rest.remove(_template)
    for _tn in _rest:
        if isinstance(_tn, (str, int)):
            _kept |= _profile_vlan_ids(_vlan_profiles.get(_tn))
    return _gone - _kept

def _group_vlan_template_lists(_inventory_base, _yaml, _template):
    # [(path below the inventory, vlan_templates list)] of the group_vars
    # files whose list names _template; unreadable files are skipped
    import os as _ros
    _host_files = set(_iter_inventory_var_files(_inventory_base, _include_group_vars=False))
    _out = []
    for _p in sorted(_iter_inventory_var_files(_inventory_base)):
        if _p in _host_files:
            continue
        try:
            with open(_p, "r") as _rf:
                _text = _rf.read()
            # most group files are large profile files without the key
            _cfg = _yaml.load(_text) if "vlan_templates" in _text else None
        except Exception:
            continue
        _vt = _cfg.get("vlan_templates") if hasattr(_cfg, "get") else None
        if isinstance(_vt, list) and _template in _vt:
            _out.append((_ros.path.relpath(_p, _inventory_base), _vt))
    return _out

def _vlans_only_from_group_lists(_cfg, _vlan_profiles, _template, _group_lists):
    # {VLAN id: [group file, ...]}: the ids of _template a host has from
    # nothing else when it takes its vlan_templates from one of _group_lists
    # (the result of _group_vlan_template_lists). Only a host WITHOUT a
    # vlan_templates key can: a list of its own, even an empty one, replaces
    # the group lists. NFA does not resolve group membership, so such a host
    # is judged as a possible member of each file.
    _out = {}
    if hasattr(_cfg, "get") and "vlan_templates" not in _cfg:
        for _gf, _gl in _group_lists:
            _as_member = {"vlan_unique": _cfg.get("vlan_unique"), "vlan_templates": _gl}
            for _vid in _vlans_orphaned_by_unassign(_as_member, _vlan_profiles, _template, _all=True):
                _out.setdefault(_vid, []).append(_gf)
    return _out

def _port_profile_vlan(_port_profiles, _name):
    # The VLAN a port needs with this port profile, and whether it is the
    # untagged one of a trunk: (id or None, True or False)
    _pd = _port_profiles.get(_name) if hasattr(_port_profiles, "get") else None
    if not hasattr(_pd, "get"):
        _id = str(_name)[12:] if str(_name).startswith("ACCESS_VLAN_") else ""
        return (int(_id) if _id.isdigit() else None), False
    _trunk = _pd.get("sw_port_mode") == "trunk"
    _id = _pd.get("trunk_untagged") if _trunk else _pd.get("access_vlan") if _pd.get("sw_port_mode") == "access" else None
    try:
        return int(_id), _trunk
    except (TypeError, ValueError):
        return None, _trunk

def _port_users(_ports):
    # The ports of _host_vlan_users as text, and what to do about them first
    _trunks = [_p for _p in _ports if _p.get("untagged")]
    _text = "{} {}: ".format(len(_ports), "port(s)" if _trunks else "access port(s)") + _ref_summary(
        [_p["port"] + (" (untagged VLAN of its trunk)" if _p.get("untagged") else "") + (" in " + _p["file"] if "file" in _p else "")
         for _p in _ports], 8, ", ")
    _advice = []
    if len(_trunks) < len(_ports):
        _advice.append("move the ports to another port profile")
    if _trunks:
        _advice.append("choose another native VLAN in port profile " + ", ".join(sorted(set(_p["profile"] for _p in _trunks))))
    return _text, _advice

def _host_vlan_users(_cfg, _port_profiles, _vids, _new_vrf=None):
    # Where ONE host still uses the VLAN ids _vids, as (ports, services).
    # ports: interfaces/bonds whose sw_port_profile is an access profile on
    # one of the ids (by the ACCESS_VLAN_<id> name when the profile cannot be
    # looked up), or a trunk whose untagged VLAN is one of them ("untagged").
    # The allowed list of a trunk is not counted: it is routinely a superset
    # of what one device defines. services: DHCP relay/server entries that
    # list the vlan<id> SVI. With _new_vrf, to which the SVI is about to move,
    # only those of another VRF.
    _vids = set(int(_v) for _v in _vids)
    _ports = []
    _services = []
    if not _vids or not hasattr(_cfg, "get"):
        return _ports, _services
    for _key in ("interfaces", "bonds"):
        _sect = _cfg.get(_key)
        if not hasattr(_sect, "items"):
            continue
        for _pn, _pc in _sect.items():
            _pp = _pc.get("sw_port_profile") if hasattr(_pc, "get") else None
            if not isinstance(_pp, (str, int)):
                continue
            _av, _untagged = _port_profile_vlan(_port_profiles, _pp)
            if _av in _vids:
                _ports.append({"vlan": _av, "port": str(_pn), "profile": str(_pp)})
                if _untagged:
                    _ports[-1]["untagged"] = True
    _svis = set("vlan" + str(_v) for _v in _vids)
    def _names(_val):
        # a name, a list of names or {interface: name} mappings, or a mapping
        # keyed by name
        if isinstance(_val, str):
            return [_val]
        if hasattr(_val, "keys"):
            return [str(_k) for _k in _val.keys()]
        _out = []
        if isinstance(_val, list):
            for _x in _val:
                if hasattr(_x, "get"):
                    _x = _x.get("interface")
                if _x is not None:
                    _out.append(str(_x))
        return _out
    for _key in ("dhcp_relay", "dhcp_relay6"):
        _lst = _cfg.get(_key)
        if not isinstance(_lst, list):
            continue
        for _i, _e in enumerate(_lst):
            if not hasattr(_e, "get") or _new_vrf is not None and str(_e.get("vrf") or "default") == str(_new_vrf):
                continue
            _found = set(_names(_e.get("interfaces")) + _names(_e.get("upstream")) + _names(_e.get("giaddr")))
            _sg = _e.get("server_groups")
            if hasattr(_sg, "values"):
                for _gc in _sg.values():
                    if hasattr(_gc, "get"):
                        _found |= set(_names(_gc.get("interfaces")) + _names(_gc.get("upstream")))
            for _n in sorted(_found & _svis):
                _services.append(_key + "[" + str(_i) + "] (" + _n + ")")
    _lst = _cfg.get("dhcp_server")
    if isinstance(_lst, list):
        for _i, _e in enumerate(_lst):
            if hasattr(_e, "get") and (_new_vrf is None or str(_e.get("vrf") or "default") != str(_new_vrf)):
                for _n in sorted(set(_names(_e.get("interface"))) & _svis):
                    _services.append("dhcp_server[" + str(_i) + "] (" + _n + ")")
    return _ports, _services

def _subif_external_peers(_cfg, _profiles, _sub_cfg):
    # Fabric Exit peers that live on a subinterface: the peers of a
    # fabric_exit / "External" peer group, in the bgp_profile of the
    # subinterface VRF, whose address lies inside the subinterface subnet
    # (the pairing list-external-peers shows). A peer is a member of such a
    # group in the profile (peer_groups.<group>.peers) or on the device
    # (vrfs.<vrf>.bgp.peers, where add-external-peer saves it); both count.
    # The role renders an ipv6 key of the subinterface as well as ip, so both
    # subnets count. A missing vrf key means the default VRF.
    import ipaddress as _ipa
    _out = []
    if not hasattr(_sub_cfg, "get") or not hasattr(_cfg, "get") or not hasattr(_profiles, "get"):
        return _out
    _vrf = str(_sub_cfg.get("vrf", "default"))
    _nets = []
    for _key in ("ip", "ipv6"):
        try:
            _nets.append(_ipa.ip_network(str(_sub_cfg.get(_key)), strict=False))
        except ValueError:
            continue
    if not _nets:
        return _out
    _vrfs = _cfg.get("vrfs")
    _vc = _vrfs.get(_vrf) if hasattr(_vrfs, "get") else None
    _bgp = _vc.get("bgp") if hasattr(_vc, "get") else None
    _pn = _bgp.get("bgp_profile") if hasattr(_bgp, "get") else None
    _prof = _profiles.get(_pn) if isinstance(_pn, (str, int)) else None
    _pgs = _prof.get("peer_groups") if hasattr(_prof, "get") else None
    if not hasattr(_pgs, "items"):
        return _out
    for _gn, _gc in _pgs.items():
        if not hasattr(_gc, "get") or not (_gc.get("fabric_exit", False) or _gn == "External"):
            continue
        _peers = _gc.get("peers")
        for _pr in (list(_peers.keys()) if hasattr(_peers, "keys") else (_peers if isinstance(_peers, list) else [])):
            try:
                _addr = _ipa.ip_address(str(_pr))
            except ValueError:
                continue
            if any(_addr in _n for _n in _nets):
                _out.append({"peer": str(_pr), "vrf": _vrf, "bgp_profile": str(_pn), "peer_group": str(_gn)})
    # Peers of the device itself. One without a peer_group of its own is in
    # the group the role puts it in: the first peer group of the profile that
    # is not a dynamic-neighbor listen-range group (as list-external-peers).
    _exit = set(str(_gn) for _gn, _gc in _pgs.items()
                if _gn == "External" or (hasattr(_gc, "get") and _gc.get("fabric_exit", False)))
    _hp = _bgp.get("peers")
    if _exit and (hasattr(_hp, "keys") or isinstance(_hp, list)):
        _dn = _bgp.get("dynamic_neighbor")
        _lr = _dn.get("listen_range") if hasattr(_dn, "get") else None
        _dyn = set(str(_v) for _v in _lr.values()) if hasattr(_lr, "values") else set()
        _first = next((str(_gn) for _gn in _pgs if str(_gn) not in _dyn), None)
        _seen = set(_peer_canon(_e["peer"]) for _e in _out)
        for _pr in list(_hp):
            _pc = _hp.get(_pr) if hasattr(_hp, "get") else None
            _gn = (_pc.get("peer_group") if hasattr(_pc, "get") else None) or _first
            if _gn is None or str(_gn) not in _exit or _peer_canon(_pr) in _seen:
                continue
            try:
                _addr = _ipa.ip_address(str(_pr))
            except ValueError:
                continue
            if any(_addr in _n for _n in _nets):
                _seen.add(_peer_canon(_pr))
                _out.append({"peer": str(_pr), "vrf": _vrf, "bgp_profile": str(_pn), "peer_group": str(_gn)})
    return _out

def _unpin_l3vni_vlan(_host_data, _group, _vrf_name, _elsewhere=()):
    # Takes the top-level vxlan_int entry of a VRF away with the VRF, before
    # the VRF leaves vrfs. Only an entry NFA wrote goes: its VLAN is the
    # vxlan_int key of the VRF stanza, the VLAN the group mappings agree on,
    # or one of _elsewhere, the VLANs the other devices that have the VRF map
    # it to (Assign VRF copies the entry of such a device). Any other entry
    # was written by hand and stays. _group is the result of
    # _load_group_vxlan_int, or None when the group mappings could not be
    # read. Returns True when the mapping changed.
    _host_map = _host_data.get("vxlan_int")
    _host_vrfs = _host_data.get("vrfs")
    if not hasattr(_host_map, "items") or not hasattr(_host_vrfs, "keys"):
        return False
    _stanza = _host_vrfs.get(_vrf_name)
    _written = set(str(_v) for _v in _elsewhere)
    if hasattr(_stanza, "get") and _stanza.get("vxlan_int") is not None:
        _written.add(str(_stanza.get("vxlan_int")))
    if _group is not None and _group[0].get(str(_vrf_name)) is not None:
        _written.add(str(_group[0][str(_vrf_name)]))
    _gone = [_k for _k, _v in _host_map.items() if str(_k) == str(_vrf_name) and str(_v) in _written]
    if not _gone:
        return False
    # An empty mapping on the device still hides the group mappings. The key
    # goes only when no group mapping names a VRF the device keeps, so that
    # nothing starts to render.
    _left = set(str(_k) for _k in _host_vrfs.keys() if str(_k) != str(_vrf_name))
    _yaml_drop(_host_data, "vxlan_int", _gone, _group is not None and not (_left & (set(_group[0]) | set(_group[1]))))
    return True

def _vlan_templates_in_group_vars(_inventory_base):
    # True when a group_vars file sets vlan_templates. An empty list in a host
    # file then overrides the inherited one, so removing the last entry must
    # leave it there. A group_vars file that cannot be read counts as one.
    _host_files = set(_iter_inventory_var_files(_inventory_base, _include_group_vars=False))
    for _p in _iter_inventory_var_files(_inventory_base):
        if _p in _host_files:
            continue
        try:
            _cfg = _load_inventory_yaml(_p)
        except Exception:
            return True
        if hasattr(_cfg, "get") and "vlan_templates" in _cfg:
            return True
    return False

def _yaml_keep(_parent, _pkey, _left, _drop_empty=False):
    # Shrinks the mapping or list _parent[_pkey] to the keys or items in
    # _left. ruamel stores the comment lines that follow a block on its last
    # entry, and a plain del or remove of that entry deletes them: here they
    # stay behind what is left, or, when the emptied block goes as well
    # (_drop_empty), move behind the key in front of it. A block that stays
    # empty becomes a plain {} or [] next to its key, with the lines that
    # stood between the key and the first entry behind it: ruamel writes an
    # emptied block whose key carries a comment as {} or [] at column 0, and
    # a plain [] behind such lines without the line break after it. Neither
    # file parses. Needs NFA_VALIDATORS_DEF (_yaml_set, _yaml_del).
    _coll = _parent[_pkey]
    if _left and isinstance(_coll, list):
        _yaml_set(_parent, _pkey, list(_left))
    elif _left:
        for _k in [_k for _k in _coll if _k not in _left]:
            _yaml_del(_coll, _k)
    elif _drop_empty:
        _yaml_del(_parent, _pkey)
    else:
        _rest = ""
        try:
            _rest = _yaml_tail_take(_parent, _pkey)
        except Exception:
            pass
        # ruamel 0.17 holds the lines above the first entry of a list that
        # starts at the column of its key on that entry, not on the key
        _lead = []
        try:
            _first = _coll.ca.items.get(0 if isinstance(_coll, list) else next(iter(_coll)))
            _lead = list((_first[1] if _first else None) or [])
        except Exception:
            pass
        _parent[_pkey] = [] if isinstance(_coll, list) else {}
        try:
            _toks = _parent.ca.items.get(_pkey)
            _inner = list((_toks[3] if _toks else None) or [])
            if _inner:
                # Taken off the key first, so that a failure below loses the
                # lines but still leaves a file that parses
                _toks[3] = None
            _inner += [_t for _t in _lead if not any(_t is _i for _i in _inner)]
            if _inner:
                _rest = "".join(" " * _t.start_mark.column + _t.value for _t in _inner) + _rest
        except Exception:
            pass
        try:
            _yaml_tail_give(_parent, _pkey, _rest)
        except Exception:
            pass

def _yaml_del_in(_parent, _pkey, _key):
    # del _parent[_pkey][_key] for a caller that drops the mapping
    # _parent[_pkey] once it is empty. The comment lines that follow the key
    # move behind the key in front of it, or, when it is the only key, behind
    # the key in front of _pkey, where a del of the emptied mapping leaves
    # them. Needs NFA_VALIDATORS_DEF.
    _coll = _parent[_pkey]
    if len(_coll) == 1:
        try:
            _own = _yaml_own_keys(_parent)
            _pos = _own.index(_pkey)
            if _pos > 0:
                _yaml_tail_give(_parent, _own[_pos - 1], _yaml_tail_take(_parent, _pkey))
        except Exception:
            pass
    _yaml_del(_coll, _key)

def _yaml_drop(_parent, _pkey, _gone, _drop_empty=False):
    # _yaml_keep for the entries _gone of the mapping _parent[_pkey]. The
    # comment lines that follow an entry introduce the one after it:
    # _yaml_keep moves them behind the entry in front, and the first entry of
    # a mapping has none. Its lines go where the lines between the parent key
    # and the first entry are stored, so that they still stand in front of the
    # entry that comes first afterwards. Best effort, as in _yaml_keep: a
    # failure loses the lines, never the save.
    _coll = _parent[_pkey]
    _left = [_k for _k in _coll if _k not in _gone]
    _lead = ""
    if _left:
        try:
            for _k in _yaml_own_keys(_coll):
                if _k in _left:
                    break
                _lead += _yaml_tail_take(_coll, _k)
        except Exception:
            pass
    _yaml_keep(_parent, _pkey, _left, _drop_empty)
    _yaml_lead(_parent, _pkey, _lead)

def _yaml_drop_item(_parent, _pkey, _index):
    # As _yaml_drop, for the entry _index of the list _parent[_pkey]. The key
    # goes with the last entry.
    _left = [_e for _i, _e in enumerate(_parent[_pkey]) if _i != _index]
    if _left:
        _yaml_set(_parent, _pkey, _left)
    else:
        _yaml_del(_parent, _pkey)

def _fabric_port_reasons(_ansible_dir, _device, _host):
    # {port: why} for the ports that carry the fabric itself, by the rule of
    # Fabric Migration. Empty when it cannot be told.
    import os as _ros
    import sys as _rsys
    _rsys.path.insert(0, _ros.environ.get("NFA_DIR", ""))
    try:
        from migration_bounce import fabric_ports, load_bgp_profiles, with_group_vrfs
    except ModuleNotFoundError:
        from nfa.migration_bounce import fabric_ports, load_bgp_profiles, with_group_vrfs
    try:
        return fabric_ports(with_group_vrfs(_ansible_dir, _device, _host), load_bgp_profiles(_ansible_dir))
    except Exception:
        return {}

def _no_bond_member_reason(_name, _host, _fabric):
    # Why a port cannot become a member of a bond, or None
    import re as _rre
    if not _rre.fullmatch("swp[0-9]+(s[0-9]+)?", _name):
        return "{} is not the name of a port, such as swp5".format(_name)
    if _name in _fabric:
        return "{} is a port of the fabric ({})".format(_name, _fabric[_name])
    _ports = _host.get("interfaces")
    _port = _ports.get(_name) if hasattr(_ports, "get") else None
    if hasattr(_port, "get") and _port.get("subinterfaces"):
        return "{} carries sub-interfaces ({})".format(_name, ", ".join("{}.{}".format(_name, _s) for _s in _port["subinterfaces"]))
    if hasattr(_port, "get") and _port.get("breakout") and not str(_port["breakout"]).startswith("1x"):
        return "{} is broken out ({}); name one of its ports, such as {}s0".format(_name, _port["breakout"], _name)
    return None

def _port_address_problem(_host, _vlan_profiles, _name, _ip, _vrf):
    # Why _ip cannot be the address of the port or sub-interface _name: no prefix
    # length, or a subnet that the device has in that VRF already, on another
    # port or as the SVI of one of its VLANs. One address on several unnumbered
    # ports, a /32 or /128, is right. Returns the error text or None.
    import ipaddress as _cip
    _text = str(_ip).strip()
    if "/" not in _text:
        return "{} has no prefix length, such as /31".format(_text)
    try:
        _mine = _cip.ip_interface(_text)
    except ValueError:
        return None
    _vrf = str(_vrf or "default")
    _used = []
    _ports = _host.get("interfaces")
    for _pn, _pc in (_ports.items() if hasattr(_ports, "items") else ()):
        if not hasattr(_pc, "get"):
            continue
        _used.append((str(_pn), _pc.get("ip"), _pc.get("vrf")))
        _subs = _pc.get("subinterfaces")
        for _sn, _sc in (_subs.items() if hasattr(_subs, "items") else ()):
            if hasattr(_sc, "get"):
                _used.append(("{}.{}".format(_pn, _sn), _sc.get("ip"), _sc.get("vrf")))
    _names = _host.get("vlan_templates")
    _unique = _host.get("vlan_unique")
    _sets = [_vlan_profiles.get(_t) for _t in _names] if isinstance(_names, list) and hasattr(_vlan_profiles, "get") else []
    _sets += list(_unique.values()) if hasattr(_unique, "values") else []
    for _set in _sets:
        _vlans = _set.get("vlans") if hasattr(_set, "get") else None
        for _vid, _vc in (_vlans.items() if hasattr(_vlans, "items") else ()):
            for _k in ("ip", "vrr_vip", "even_ip", "odd_ip") if hasattr(_vc, "get") else ():
                _used.append(("VLAN {}".format(_vid), _vc.get(_k), _vc.get("vrf")))
    for _where, _other, _in in _used:
        if _where == str(_name) or not _other or str(_in or "default") != _vrf:
            continue
        try:
            _o = _cip.ip_interface(str(_other).strip())
        except ValueError:
            continue
        if _o == _mine and _mine.network.num_addresses == 1:
            continue
        if _o.version == _mine.version and _o.network.overlaps(_mine.network):
            return "{} overlaps {} of {} in VRF {}".format(_text, _other, _where, _vrf)
    return None

def _link_peer_problem(_local, _peer, _typed, _groups):
    # Why _peer cannot be the BGP neighbor behind a sub-interface with the
    # address _local (_typed is what was entered for it), or None: it is another
    # address of the subnet. A peer group among _groups with multihop_ttl has
    # neighbors that are further away.
    import ipaddress as _cip
    _mine, _far = _cip.ip_interface(str(_local).strip()), _cip.ip_address(str(_peer).strip())
    if _far == _mine.ip:
        return "The peer {} is the local IP itself".format(_far)
    if any(hasattr(_g, "get") and _g.get("multihop_ttl") for _g in _groups):
        return None
    if _far.version != _mine.version or _far not in _mine.network:
        return "The peer {} is not in the subnet of the local IP, {}".format(_far, _mine.network) + (
            "" if "/" in str(_typed) else ". {} was entered without a prefix length and taken as {}; write it, such as {}/30".format(_typed, _mine, _typed))
    return None

def _missing_vlan_note(_inventory_base, _yaml, _host, _device, _profile):
    # A port profile names a VLAN, and the bridge of the device has it only when
    # one of the VLAN profiles of the device defines it; VLAN 1 is there without
    # one. Returns a sentence for the answer, or "". Not judged when it cannot
    # be told from which group the device takes its VLANs.
    _vid, _untagged = _port_profile_vlan(_load_group_all(_inventory_base, _yaml, "sw_port_profiles.yaml", "sw_port_profiles"), _profile) if _profile else (None, False)
    if _vid in (None, 1) or "vlan_templates" not in _host and not _inherited_vars(_inventory_base, _device).get("vlan_templates", (None, "", True))[2]:
        return ""
    if _vid in _device_vlan_ids(_inventory_base, _yaml, _host, _device):
        return ""
    return "{} has no VLAN {}, which port profile {} needs{}. Assign that VLAN to {} as well.".format(
        _device, _vid, _profile, " as its untagged VLAN" if _untagged else "", _device)

def _l3vni_vlan_by_device(_inventory_base, _vrf_name):
    # {device: VLAN} for the devices that have the VRF and name it in their
    # own top-level vxlan_int mapping. Assign VRF copies that entry to
    # another device, so removing the VRF there recognises it by this. A
    # host file that cannot be read is left out: its entry is not known.
    import os as _ros
    _out = {}
    for _p in _iter_inventory_var_files(_inventory_base, _include_group_vars=False):
        try:
            _cfg = _load_inventory_yaml(_p)
        except Exception:
            continue
        _vrfs = _cfg.get("vrfs") if hasattr(_cfg, "get") else None
        _map = _cfg.get("vxlan_int") if hasattr(_cfg, "get") else None
        if not hasattr(_vrfs, "keys") or not hasattr(_map, "items"):
            continue
        if str(_vrf_name) not in [str(_k) for _k in _vrfs.keys()]:
            continue
        for _k, _v in _map.items():
            if str(_k) == str(_vrf_name) and _v is not None:
                _out[_ros.path.basename(_p).rsplit(".", 1)[0]] = _v
    return _out'
# Shared device-name pattern for the telemetry actions below (same charset as
# the download-file/start-clsupport/start-live-capture validators).
NFA_DEVICE_NAME_RE='[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}'
export NFA_DEVICE_NAME_RE
_FABRIC_ACTION=$(echo "$QUERY_STRING" | grep -oP 'action=\K[^&]*' | head -1)
case "$_FABRIC_ACTION" in
    ansible-status|list-devices|get-telemetry-config|get-active-telemetry-devices|prometheus-query|prometheus-query-range)
        require_auth ;;
    *)
        require_admin ;;
esac

# State-changing actions that take no request body are POST only: a GET can be
# issued by an image or a link in a page of this site, also through a redirect
# from another server, and would run in the admin's session.
case "$_FABRIC_ACTION" in
    start-telemetry-stack|stop-telemetry-stack|remove-telemetry-stack)
        if [ "$REQUEST_METHOD" != "POST" ]; then
            echo "Status: 405 Method Not Allowed"
            echo "Allow: POST"
            echo "Content-Type: application/json"
            echo ""
            # The same answer as the ansible-api.sh gate: a page that was
            # loaded before the update still sends GET and shows this text.
            echo '{"success": false, "stale_page": true, "error": "POST required. Nothing was changed. If you used a button in an NFA page, that page was loaded before NFA was updated: copy any unsaved text, reload the page and try again."}'
            exit 0
        fi
        ;;
esac

# Use the same data parser as Setup/Ansible Editor. Setup saves quoted values;
# treating those quotes as part of the directory breaks every inventory path.
if [[ ! -x /usr/local/bin/nfa-config ]]; then
    echo "Content-Type: application/json"
    echo ""
    echo '{"success": false, "error": "Required runtime config helper is missing; run install.sh to repair this installation."}'
    exit 0
fi
if ! NFA_CONFIG_ASSIGNMENTS=$(/usr/local/bin/nfa-config --require-config 2>/dev/null); then
    echo "Content-Type: application/json"
    echo ""
    echo '{"success": false, "error": "Runtime configuration is missing or unreadable; run install.sh to repair this installation."}'
    exit 0
fi
eval "$NFA_CONFIG_ASSIGNMENTS"
# NoNe = explicitly disabled, treat as empty
if [[ "$ANSIBLE_DIR" == "NoNe" ]]; then
    ANSIBLE_DIR=""
fi

# Export for Python scripts
export ANSIBLE_DIR NFA_DIR

# Serialize concurrent YAML read-modify-write across admin edits.
# A single process-wide advisory lock (held on fd 9 until this CGI process
# exits) protects bgp_profiles.yaml / vlan_profiles.yaml / sw_port_profiles.yaml
# and host_vars/*.yaml from lost-update races between concurrent admins.
# Ansible Editor also holds this lock for edits/git/deploy/diff/generate,
# including the lifetime of detached jobs that inherit fd 9.
# Lock files live in a private setgid directory instead of world-writable /tmp
# (same idea as $WEB_ROOT/.inventory.lock). Both the NFA CLI/AI user and the
# www-data CGI worker execute this API, so the directory must retain group
# traversal/write access and every lock must inherit the shared web group.
# Acquisition fails CLOSED: proceeding without the lock would silently
# re-enable the races it exists to prevent.
FABRIC_LOCK_DIR="${FABRIC_LOCK_DIR:-$(cd -- "$(dirname "$0")" && pwd)/.locks}"
FABRIC_LOCK_GROUP="${FABRIC_LOCK_GROUP:-www-data}"
if mkdir -p "$FABRIC_LOCK_DIR" 2>/dev/null; then
    chgrp "$FABRIC_LOCK_GROUP" "$FABRIC_LOCK_DIR" 2>/dev/null || true
    chmod 2770 "$FABRIC_LOCK_DIR" 2>/dev/null || true
fi
export FABRIC_LOCK_DIR
FABRIC_LOCK_FILE="${FABRIC_LOCK_FILE:-$FABRIC_LOCK_DIR/fabric-api.lock}"
export FABRIC_LOCK_FILE
# The shell redirection in acquire_lock otherwise applies the caller's umask
# and can create a 0640/0644 inode that the other runtime identity cannot open.
# Pre-create/fix it while its creator owns it; setgid supplies the shared group.
if (umask 0007; : >>"$FABRIC_LOCK_FILE") 2>/dev/null; then
    chmod 660 "$FABRIC_LOCK_FILE" 2>/dev/null || true
fi
# Compose knows a stack by the name of its folder: one of the site in a folder "telemetry" too would be started
# anew with the files of NFA, stopped, or removed with its metrics.
no_stack_beside() {
    local others
    others=$(docker ps -a --filter label=com.docker.compose.project=telemetry --format '{{.Names}}' 2>/dev/null |
        grep -vxE 'nfa-(otel-collector|prometheus|alertmanager)' | paste -sd' ' || true)
    [ -n "$others" ] || return 0
    printf '{"success": false, "error": "Another stack of this server has the same name for Docker Compose, telemetry (%s). Nothing was done. Give that one another name first, with COMPOSE_PROJECT_NAME in the file .env beside its Compose file."}\n' "$others"
    exit 0
}

acquire_lock() {
    if ! exec 9>>"$FABRIC_LOCK_FILE" 2>/dev/null; then
        echo '{"success": false, "error": "Could not open config lock file"}'
        exit 0
    fi
    # A detached Ansible job may own this lock for minutes. Return promptly
    # instead of occupying a CGI worker while waiting for that job to finish.
    if ! flock -n 9 2>/dev/null; then
        echo '{"success": false, "locked": true, "error": "Another config edit or Ansible job is running; please retry when it finishes"}'
        exit 0
    fi
    if [[ -f "$ANSIBLE_DIR/.nfa-write-journal.json" ]] &&
       ! python3 "$NFA_DIR/fabric_transactions.py" "$ANSIBLE_DIR" >&2; then
        echo '{"success": false, "error": "Interrupted config write could not be recovered; inventory is locked for repair"}'
        exit 0
    fi
}

# Output JSON header
echo "Content-Type: application/json"
case "$_FABRIC_ACTION" in
    # nginx passes their lines on as they come
    check-telemetry-capability|run-telemetry-commands) echo "X-Accel-Buffering: no" ;;
esac
echo ""

# Parse query string
parse_query() {
    local query="$QUERY_STRING"
    # Parse action
    ACTION=$(echo "$query" | grep -oP 'action=\K[^&]*' | head -1)
    # Parse hostname
    HOSTNAME=$(echo "$query" | grep -oP 'hostname=\K[^&]*' | head -1 | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
}

# Read the whole POST body into POST_DATA, bounded by CONTENT_LENGTH.
# 'read -r' stopped at the first newline, so pretty-printed (multi-line) JSON
# was truncated to '{' and misreported as missing fields. Bodies are also
# capped below execve's per-env-string limit (~128 KiB, E2BIG): a larger body
# would make 'python3 <<heredoc' fail to exec and return an empty response.
# Non-empty bodies must be valid JSON so malformed input is reported as such
# instead of being silently parsed to {}. Callers still 'export POST_DATA'
# themselves (migrate_port_profiles must NOT export: it hands the body to
# python via a temp file to allow bodies above the env-string limit).
read_post_body() {
    local max_body="${1:-131000}"
    if [[ "${CONTENT_LENGTH:-}" =~ ^[0-9]+$ ]] && (( CONTENT_LENGTH > max_body )); then
        echo '{"success": false, "error": "Request body too large"}'
        exit 0
    fi
    if [[ "${CONTENT_LENGTH:-}" =~ ^[0-9]+$ ]] && (( CONTENT_LENGTH > 0 )); then
        POST_DATA=$(dd bs=4096 count=$(( (CONTENT_LENGTH + 4095) / 4096 )) \
            iflag=fullblock 2>/dev/null | head -c "$CONTENT_LENGTH")
    else
        POST_DATA=$(head -c "$max_body")
    fi
    if [[ -n "$POST_DATA" ]] && \
       ! printf '%s' "$POST_DATA" | python3 -c 'import sys, json; sys.exit(not isinstance(json.load(sys.stdin), dict))' 2>/dev/null; then
        echo '{"success": false, "error": "Invalid JSON body"}'
        exit 0
    fi
}

# List devices from inventory
# Priority: Ansible inventory -> devices.yaml fallback
list_devices() {
    # Try Ansible inventory first
    local hosts_file=""
    if [[ -n "$ANSIBLE_DIR" ]]; then
        if [[ -f "$ANSIBLE_DIR/inventory/inventory.ini" ]]; then
            hosts_file="$ANSIBLE_DIR/inventory/inventory.ini"
        elif [[ -f "$ANSIBLE_DIR/inventory/hosts" ]]; then
            hosts_file="$ANSIBLE_DIR/inventory/hosts"
        fi
    fi

    # Fallback: devices.yaml
    local devices_yaml="${NFA_DIR:-/home/nfa/nfa}/devices.yaml"

    export INVENTORY_FILE="$hosts_file"
    export DEVICES_YAML="$devices_yaml"

    python3 << 'PYTHON'
import sys
import json
import os
import re
import shlex

hosts_file = os.environ.get('INVENTORY_FILE', '')
devices_yaml = os.environ.get('DEVICES_YAML', '')
source = None
devices = {}
ansible_only = []

sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import read_inventory
    from parse_devices import load_provision_devices
except ModuleNotFoundError:
    from nfa.fabric_inventory import read_inventory
    from nfa.parse_devices import load_provision_devices

# --- Try Ansible inventory first ---
if hosts_file and os.path.isfile(hosts_file):
    source = 'ansible'
    skip_groups = {'local', 'all', 'ungrouped'}
    try:
        groups, _ = read_inventory(hosts_file)
        devices = {group: [{'hostname': name, 'ip': address} for name, address in members.items()]
                   for group, members in groups.items() if group not in skip_groups and members}
        try:
            own = load_provision_devices(devices_yaml)[1]
        except (OSError, ValueError):
            own = []
        known = {name: ip for ip, _, name, _ in own}
        # A firewall in the inventory, for one: NFA collects nothing from it
        addresses = set(known.values())
        ansible_only = sorted({device['hostname'] for members in devices.values() for device in members
                               if device['hostname'] not in known and device['ip'] not in addresses}) if known else []
        # An inventory may leave its addresses to host_vars: NFA's own list has them
        for device in (device for members in devices.values() for device in members if not device['ip']):
            device['ip'] = known.get(device['hostname'])
        # For the pages that ask a switch: NFA watches a new one before Ansible knows it
        if 'all=1' in os.environ.get('QUERY_STRING', '').split('&'):
            listed = {device[key] for members in devices.values() for device in members for key in ('hostname', 'ip')}
            for ip, _, name, role in own:
                if name not in listed and ip not in listed:
                    devices.setdefault(role or 'all', []).append({'hostname': name, 'ip': ip})
    except (ValueError, OverflowError) as exc:
        print(json.dumps({'success': False, 'error': f'Cannot expand Ansible inventory: {exc}'}))
        sys.exit(0)
    except Exception as e:
        devices = {}
        source = None

# --- Fallback: devices.yaml ---
if not devices and devices_yaml and os.path.isfile(devices_yaml):
    source = 'devices.yaml'
    try:
        import yaml
        with open(devices_yaml, 'r') as f:
            config = yaml.safe_load(f) or {}
        devs = config.get('devices', {})
        if devs:
            for ip_addr, device_config in devs.items():
                hostname = None
                role = None
                if isinstance(device_config, str):
                    # Parse "Hostname @role" format; the role characters are
                    # those of parse_devices.py ('-' and '.' are valid)
                    match = re.match(r'^(.+?)\s+@([A-Za-z0-9_.-]+)$', device_config.strip())
                    if match:
                        hostname = match.group(1).strip()
                        role = match.group(2).lower()
                    else:
                        hostname = device_config.strip()
                elif isinstance(device_config, dict):
                    hostname = device_config.get('hostname')
                    if hostname is None or not str(hostname).strip():
                        raise ValueError(f'Missing hostname for {ip_addr}')
                    hostname = str(hostname).strip()
                    role = device_config.get('role')
                    role = None if role is None or role is False else str(role).strip().lower()
                else:
                    continue
                group = role if role else 'all'
                if group not in devices:
                    devices[group] = []
                devices[group].append({
                    'hostname': hostname,
                    'ip': str(ip_addr)
                })
    except Exception as e:
        print(json.dumps({'success': False, 'error': f'Failed to parse devices.yaml: {e}'}))
        sys.exit(0)

if devices:
    print(json.dumps({
        'success': True,
        'devices': devices,
        'source': source,
        'ansible_only': ansible_only
    }))
else:
    print(json.dumps({
        'success': False,
        'no_devices': True,
        'error': 'No devices yet. Add them under Assets → Edit Devices.'
    }))
PYTHON
}

# Get device configuration
get_device() {
    local hostname="$1"
    
    if [[ -z "$hostname" ]]; then
        echo '{"success": false, "error": "Hostname is required"}'
        return
    fi
    
    local host_vars_file="$ANSIBLE_DIR/inventory/host_vars/${hostname}.yaml"

    export DEVICE_HOSTNAME="$hostname"

    # Python script to parse host_vars and find device info
    # Host vars file is optional - some devices (like spines) may not have it
    python3 << 'PYTHON'
import sys
import json
import glob
import hashlib
import io
import yaml  # PyYAML - faster for read-only operations
import os
import re

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
hostname = os.environ.get('DEVICE_HOSTNAME', '')
if not re.match(r'^[A-Za-z0-9_.-]+$', hostname):
    print(json.dumps({'success': False, 'error': 'Invalid hostname'}))
    sys.exit(0)
host_vars_file = f"{ansible_dir}/inventory/host_vars/{hostname}.yaml"
# Same rule as the writers: <host>.yaml, else <host>.yml. With both present
# Ansible loads only <host>.yml (the first match of its extension list), so
# what is shown and edited here never reaches the generated config.
host_vars_warning = None
_yml_file = f"{ansible_dir}/inventory/host_vars/{hostname}.yml"
if os.path.exists(_yml_file):
    if os.path.exists(host_vars_file):
        host_vars_warning = (
            f"{hostname} has two host_vars files: {hostname}.yaml and {hostname}.yml. "
            f"Ansible loads only {hostname}.yml; NFA shows and edits {hostname}.yaml, "
            "so this page and any change made here do not reach the generated config. "
            "Merge them into one file and delete the other.")
    else:
        host_vars_file = _yml_file
# Ansible looks for host_vars/<host> itself (a directory, or a file without an
# extension) before any extension and stops there, so the file read here is
# then never loaded (the rule migrate-port-profiles refuses a device by).
_bare = f"{ansible_dir}/inventory/host_vars/{hostname}"
if os.path.exists(_bare):
    _shadow = f"host_vars/{hostname}/" if os.path.isdir(_bare) else f"host_vars/{hostname}"
    if os.path.exists(host_vars_file):
        _edited = os.path.basename(host_vars_file)
        host_vars_warning = (
            f"{hostname} has {_shadow} next to {_edited}. "
            f"Ansible loads only {_shadow}; NFA shows and edits {_edited}, "
            "so this page and any change made here do not reach the generated config. "
            "Merge them into one and delete the other.")
    else:
        host_vars_warning = (
            f"{hostname} keeps its variables in {_shadow}, which NFA does not read. "
            f"What this page shows is not what Ansible loads, and a change made here is refused: "
            f"Ansible ignores {hostname}.yaml next to {_shadow}.")
# Fallback: try inventory.ini first, then hosts
hosts_file = None
for name in ['inventory.ini', 'hosts']:
    path = f"{ansible_dir}/inventory/{name}"
    if os.path.exists(path):
        hosts_file = path
        break
if not hosts_file:
    hosts_file = f"{ansible_dir}/inventory/hosts"  # default for error message
port_profiles_file = f"{ansible_dir}/inventory/group_vars/all/sw_port_profiles.yaml"
vlan_profiles_file = f"{ansible_dir}/inventory/group_vars/all/vlan_profiles.yaml"

try:
    # Read host_vars (optional - some devices like spines may not have it)
    config = {}
    # sha256 of the bytes parsed below: the page posts it back with a save
    # (expected_revision). One read, so that the config and its revision
    # are always the same state of the file.
    revision = ''
    if os.path.exists(host_vars_file):
        with open(host_vars_file, 'rb') as f:
            host_vars_raw = f.read()
        revision = hashlib.sha256(host_vars_raw).hexdigest()
        # Parsed through a stream that carries the file name: a YAML error
        # then names the file, as it did when the open file was parsed. A
        # bare byte string is reported as "<byte string>", which does not
        # say whether host_vars or vlan_profiles.yaml (below) is broken.
        host_vars_stream = io.BytesIO(host_vars_raw)
        host_vars_stream.name = host_vars_file
        class _HostLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
            pass
        # A password that ansible-vault encrypted (!vault) does not close the page of the device
        _HostLoader.add_multi_constructor('!', lambda _loader, _tag, _node: '(encrypted)' if _tag == 'vault'
                                          else _node.value if isinstance(_node, yaml.ScalarNode) else None)
        config = yaml.load(host_vars_stream, Loader=_HostLoader) or {}
    
    sys.path.insert(0, os.environ.get('NFA_DIR', ''))
    try:
        from migration_bounce import fabric_ports, load_bgp_profiles, inventory_info, with_group_vrfs
        from fabric_inventory import filled
    except ModuleNotFoundError:
        from nfa.migration_bounce import fabric_ports, load_bgp_profiles, inventory_info, with_group_vrfs
        from nfa.fabric_inventory import filled
    groups, address = inventory_info(ansible_dir, hostname)
    device_info = {'hostname': hostname, 'group': groups[0] if groups else None, 'ip': address}
    # Groups that disagree must not keep the device from opening; only the
    # migration writer and the port bounce refuse it.
    inherited_conflicts = []
    config = filled(with_group_vrfs(ansible_dir, hostname, config, groups, inherited_conflicts))
    inherited_warning = {'inherited_warning': (
        f"{'; '.join(inherited_conflicts)}. This page shows one of the definitions, and Ansible may use "
        "another. Fabric Migration refuses the device until they agree or its own host_vars file sets them."
    )} if inherited_conflicts else {}

    # Load port profiles for VLAN resolution
    port_profiles = {}
    if os.path.exists(port_profiles_file):
        with open(port_profiles_file, 'r') as f:
            pp_config = filled(yaml.load(f, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)) or {})
            port_profiles = pp_config.get('sw_port_profiles', {})
    
    # Ports the role renders as BGP unnumbered neighbors, and MLAG peerlink
    # members. Fabric Migration does not offer them; migrate-port-profiles
    # and the port bounce refuse them with the same helper. Informational
    # here: a problem with it must not fail the pages that only read config.
    try:
        fabric_bgp_profiles = load_bgp_profiles(ansible_dir)
    except Exception:
        fabric_bgp_profiles = {}  # the migration writer independently refuses unreadable profiles
    fabric_port_map = fabric_ports(config, fabric_bgp_profiles)

    # Load VLAN profiles for VRF and IP resolution
    vlan_to_vrf = {}
    vlan_profiles_data = {}
    vxlan_int_mapping = {}  # VRF name -> VLAN ID for L3VNI interface
    vlan_profiles_revision = ''  # same rule as revision, for the Edit VLAN form
    
    if os.path.exists(vlan_profiles_file):
        with open(vlan_profiles_file, 'rb') as f:
            vlan_profiles_raw = f.read()
            vlan_profiles_revision = hashlib.sha256(vlan_profiles_raw).hexdigest()
            # Named like the host_vars stream above, for the error text
            vlan_profiles_stream = io.BytesIO(vlan_profiles_raw)
            vlan_profiles_stream.name = vlan_profiles_file
            vp_config = filled(yaml.load(vlan_profiles_stream, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)) or {})
            
            vlan_profiles = vp_config.get('vlan_profiles', {})
            # Build VLAN ID to VRF mapping and VLAN profile data
            for profile_name, profile_data in vlan_profiles.items():
                if profile_data and profile_data.get('vlans'):
                    vrr_enabled = profile_data.get('vrr', {}).get('state', False)
                    vlan_ids = sorted([int(v) for v in profile_data['vlans'].keys()])
                    
                    # Build vlan_to_vrf mapping for all VLANs
                    for vlan_id, vlan_config in profile_data['vlans'].items():
                        if vlan_config and 'vrf' in vlan_config:
                            vlan_to_vrf[str(vlan_id)] = vlan_config['vrf']
                    
                    # Get first VLAN's config for description/VRF etc
                    first_vlan_id = vlan_ids[0] if vlan_ids else None
                    first_vlan_config = profile_data['vlans'].get(str(first_vlan_id)) or profile_data['vlans'].get(first_vlan_id) or {}
                    
                    # Get last VLAN's l2vni for range profiles
                    last_vlan_id = vlan_ids[-1] if vlan_ids else None
                    last_vlan_config = profile_data['vlans'].get(str(last_vlan_id)) or profile_data['vlans'].get(last_vlan_id) or {}
                    
                    # Determine VLAN ID display (single or range)
                    if len(vlan_ids) == 1:
                        vlan_id_display = str(vlan_ids[0])
                    else:
                        vlan_id_display = f"{vlan_ids[0]}-{vlan_ids[-1]}"
                    
                    # Store VLAN profile info for SVI section
                    vlan_profiles_data[profile_name] = {
                        'vlan_id': vlan_id_display,
                        'vlan_count': len(vlan_ids),
                        'description': first_vlan_config.get('description', ''),
                        'vrf': first_vlan_config.get('vrf', 'default'),
                        'l2vni': last_vlan_config.get('l2vni'),
                        'vrr_enabled': vrr_enabled,
                        'vrr_vip': first_vlan_config.get('vrr_vip'),
                        'even_ip': first_vlan_config.get('even_ip'),
                        'odd_ip': first_vlan_config.get('odd_ip'),
                        'ip': first_vlan_config.get('ip'),
                        'vlans': profile_data['vlans']  # Include raw vlans data
                    }
    
    # Group-level vxlan_int mappings (VRF -> L3VNI VLAN, top level). Any
    # group_vars file can carry one, and for a host Ansible lets a single one
    # win as a whole; neither group membership nor group precedence is
    # resolved here. So, by the rule of _load_group_vxlan_int (which the VRF
    # writers use), the VLAN of a VRF is reported only when every mapping
    # that may apply names the same one. The other VRFs go to
    # vxlan_int_unsure: what the role renders for them depends on the mapping
    # that wins, and the page must not conclude anything from their absence.
    class _GroupVarsLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
        pass
    # Values Ansible tags (!vault, !unsafe) are not needed; without a
    # constructor for them the safe loader rejects the whole file
    _GroupVarsLoader.add_multi_constructor('!', lambda _loader, _suffix, _node: None)
    _group_dir = os.path.join(ansible_dir, 'inventory', 'group_vars')
    _group_maps = []
    _reaches_all = _group_side = False
    for _path in (glob.glob(os.path.join(_group_dir, '**', '*.yaml'), recursive=True)
                  + glob.glob(os.path.join(_group_dir, '**', '*.yml'), recursive=True)):
        try:
            with open(_path, 'r') as f:
                _group_text = f.read()
            # Only a file that mentions the key can carry a mapping, or the side of a pair
            _group_cfg = yaml.load(_group_text, Loader=_GroupVarsLoader) if 'vxlan_int' in _group_text or 'vrr_ip' in _group_text else None
        except Exception:
            continue  # a file that does not parse is not loaded by Ansible either
        _group_side = _group_side or isinstance(_group_cfg, dict) and _group_cfg.get('vrr_ip') is not None
        _map = _group_cfg.get('vxlan_int') if isinstance(_group_cfg, dict) else None
        if isinstance(_map, dict):
            _group_maps.append({str(k): v for k, v in _map.items()})
            _reaches_all = _reaches_all or os.path.relpath(_path, _group_dir).split(os.sep)[0] in ('all', 'all.yaml', 'all.yml')
    if _group_maps and not _reaches_all:
        # No mapping reaches every host, so none at all may apply to this one
        _group_maps.append({})
    vxlan_int_unsure = set()
    for _map in _group_maps:
        for _vrf, _vlan in _map.items():
            if len(set(str(_m.get(_vrf)) for _m in _group_maps)) > 1:
                vxlan_int_unsure.add(_vrf)
            elif _vlan is not None:
                vxlan_int_mapping[_vrf] = str(_vlan)

    # A host-level vxlan_int replaces the group mapping as a whole (Ansible
    # does not merge dictionaries across precedence levels), and it is the
    # one routing_configs.j2 renders as vrf.<vrf>.evpn.vlan for this host
    if 'vxlan_int' in config:
        _host_vxlan_int = config.get('vxlan_int')
        vxlan_int_mapping = ({str(k): str(v) for k, v in _host_vxlan_int.items()}
                             if isinstance(_host_vxlan_int, dict) else {})
        vxlan_int_unsure = set()

    print(json.dumps({
        'success': True,
        'host_vars_warning': host_vars_warning,
        **inherited_warning,
        # Name of the file read above (None: the host has no host_vars file);
        # Git Reset of the page resets this file
        'host_vars_file': os.path.basename(host_vars_file) if os.path.exists(host_vars_file) else None,
        'revision': revision,
        'config': config,
        'device_info': device_info,
        'port_profiles': port_profiles,
        'fabric_ports': fabric_port_map,
        'vlan_to_vrf': vlan_to_vrf,
        'vlan_profiles': vlan_profiles_data,
        'vlan_profiles_revision': vlan_profiles_revision,
        'vxlan_int_mapping': vxlan_int_mapping,
        'vxlan_int_unsure': sorted(vxlan_int_unsure),
        'group_vrr_ip': _group_side
    }, default=str))

except Exception as e:
    print(json.dumps({
        'success': False,
        # Named here too: a host file that does not parse is the one Git
        # Reset of the page is needed for
        'host_vars_file': os.path.basename(host_vars_file) if os.path.exists(host_vars_file) else None,
        'error': str(e)
    }))
PYTHON
}

# What a device has from its groups and not in its own file: VRFs, VLANs, DHCP
# relays, ports and bonds. Without it the page called such a device one without.
get_inherited() {
    export DEVICE_HOSTNAME="$1"
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
$NFA_VLAN_CHECK_DEF
import json
import os
import re

inventory = os.path.join(os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible')), 'inventory')
hostname = os.environ.get('DEVICE_HOSTNAME', '')
if not re.match(r'^[A-Za-z0-9_.-]+$', hostname):
    print(json.dumps({'success': False, 'error': 'Invalid hostname'}))
    raise SystemExit(0)
own = set()
for path in _ansible_entity_files(os.path.join(inventory, 'host_vars'), hostname):
    try:
        own.update(_load_inventory_yaml(path) or ())
    except Exception:
        pass  # get-device names a file that does not parse
found = {}
for key, (value, path, sure) in _inherited_vars(inventory, hostname).items():
    if key in ('vrfs', 'vlan_templates', 'dhcp_relay', 'interfaces', 'bonds') and key not in own and value:
        # A list, a mapping, or an expression that Ansible computes. A relay has the name of its VRF
        names = [str(name.get('vrf') or 'default' if isinstance(name, dict) else name) for name in value] if hasattr(value, '__iter__') and not isinstance(value, str) else []
        found[key] = {'names': names, 'text': '' if names else str(value), 'file': path, 'sure': sure}
print(json.dumps({'success': True, 'inherited': found}))
PYTHON
}

# Get VLAN profiles
get_vlan_profiles() {
    local vlan_file="$ANSIBLE_DIR/inventory/group_vars/all/vlan_profiles.yaml"
    
    if [[ ! -f "$vlan_file" ]]; then
        echo '{"success": false, "error": "VLAN profiles file not found"}'
        return
    fi
    
    python3 << 'PYTHON'
import json
import yaml  # PyYAML - faster for read-only operations
import os
import sys

sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import filled
except ModuleNotFoundError:
    from nfa.fabric_inventory import filled

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
vlan_file = f"{ansible_dir}/inventory/group_vars/all/vlan_profiles.yaml"

try:
    with open(vlan_file, 'r') as f:
        config = filled(yaml.load(f, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)) or {})
    
    print(json.dumps({
        'success': True,
        'vlan_profiles': config.get('vlan_profiles', {}),
        'vxlan_int': config.get('vxlan_int', {})
    }, default=str))

except Exception as e:
    print(json.dumps({
        'success': False,
        'error': str(e)
    }))
PYTHON
}

# Bulk create VLANs
bulk_create_vlans() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
$NFA_VLAN_CHECK_DEF
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
vlan_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'vlan_profiles.yaml')

# No default range: a request without a body (a plain GET included) must not
# create VLAN 1
if not isinstance(data, dict) or data.get('start_id') in (None, '') or data.get('end_id') in (None, ''):
    print(json.dumps({'success': False, 'error': 'Start and end VLAN ID are required'}))
    exit(0)
start_id = data['start_id']
end_id = data['end_id']
profile_name = data.get('profile_name', f'VLAN_{start_id}_{end_id}_L2')
description = data.get('description', f'L2 VLANs {start_id}-{end_id}')
l2vni_offset = data.get('l2vni_offset', 100000)

import re
if not re.match(r'^[A-Za-z0-9_.-]+$', str(profile_name)):
    print(json.dumps({'success': False, 'error': 'Invalid profile name (allowed: letters, digits, _ . -)'}))
    exit(0)

# Validate (coerce first: form/API values may arrive as strings)
start_id = _v_int_range(start_id, 1, 4094)
end_id = _v_int_range(end_id, 1, 4094)
if start_id is None or end_id is None or start_id > end_id:
    print(json.dumps({'success': False, 'error': 'Invalid VLAN ID range'}))
    exit(0)

count = end_id - start_id + 1
if count > 500:
    print(json.dumps({'success': False, 'error': 'Maximum 500 VLANs at once'}))
    exit(0)

# Validate L2VNI offset: every generated l2vni (offset + vid) must be a valid VNI
l2vni_offset = _v_int_range(l2vni_offset, 0, 16777215)
if l2vni_offset is None or l2vni_offset + end_id > 16777215:
    print(json.dumps({'success': False, 'error': 'Invalid L2VNI offset (offset + VLAN ID must be 1-16777215)'}))
    exit(0)

# Load existing vlan profiles (keep full config to preserve other top-level keys like vxlan_int)
existing = {}
vlan_profiles = {}
if os.path.exists(vlan_file):
    with open(vlan_file, 'r') as f:
        existing = yaml.load(f) or {}
        vlan_profiles = existing.get('vlan_profiles', {})

# Check if profile name already exists
if profile_name in vlan_profiles:
    print(json.dumps({'success': False, 'error': f'Profile {profile_name} already exists'}))
    exit(0)

# Check if any VLAN ID in range already used in another profile
for pname, pdata in vlan_profiles.items():
    if pdata and 'vlans' in pdata:
        for vid in range(start_id, end_id + 1):
            if vid in pdata['vlans'] or str(vid) in pdata['vlans']:
                print(json.dumps({'success': False, 'error': f'VLAN ID {vid} already exists in profile {pname}'}))
                exit(0)

# An L2VNI maps exactly one VLAN id, in the profiles and in host-level vlan_unique
_defs = _vc_vlan_defs(vlan_profiles, _vc_hosts(ansible_dir, yaml))
for vid in range(start_id, end_id + 1):
    _clash = _vc_vni_conflict(l2vni_offset + vid, vid, _defs)
    if _clash:
        print(json.dumps({'success': False, 'error': _clash + '. Pick another L2VNI offset.'}))
        exit(0)
_owners = _vlan_vni_owners(os.path.join(ansible_dir, 'inventory'))
for vid in range(start_id, end_id + 1):
    _clash = _server_vlan_error(_owners, None if data.get('device') else vid, l2vni_offset + vid)
    if _clash:
        print(json.dumps({'success': False, 'error': _clash + '. Nothing was created.'}))
        exit(0)

# Create the VLAN profile with multiple VLANs inside
vlans_dict = {}
for vid in range(start_id, end_id + 1):
    vlans_dict[vid] = {
        'description': f'{description}',
        'l2vni': l2vni_offset + vid
    }

new_profile = {
    'vlans': vlans_dict
}

_yaml_set(vlan_profiles, profile_name, new_profile)
existing['vlan_profiles'] = vlan_profiles

# Created for one device (Fabric Config): a range that device would refuse is
# not created, so no profile is left behind that no device uses
if data.get('device'):
    _problems = _vc_new_profile_problems(ansible_dir, yaml, data.get('device'), profile_name, vlan_profiles)
    if _problems:
        print(json.dumps({'success': False, 'error': '; '.join(_problems) + '. Nothing was created.'}))
        exit(0)

# Write back (full config, not just vlan_profiles)
if not os.path.exists(vlan_file):
    try:
        _begin_file(vlan_file, 'vlan_profiles')
    except ValueError as e:
        print(json.dumps({'success': False, 'error': str(e)}))
        sys.exit(0)

_tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(vlan_file), suffix='.tmp')
_nfa_mode_floor(_tmp_fd, vlan_file)
try:
    with os.fdopen(_tmp_fd, 'w') as _tmp_f:
        yaml.dump(existing, _tmp_f)
    shutil.move(_tmp_path, vlan_file)
except:
    if os.path.exists(_tmp_path): os.unlink(_tmp_path)
    raise

# created_vlans keeps VLAN IDs for display counts; created_profiles carries the
# vlan_profiles.yaml profile name(s) that assign-vlans/vlan_templates expect.
_note = _l3vni_vlan_note(_owners, range(start_id, end_id + 1))
print(json.dumps(dict({'success': True, 'message': f'Created {count} VLANs in profile {profile_name}', 'created_vlans': list(range(start_id, end_id + 1)), 'created_profiles': [profile_name]}, **({'warning': _note} if _note else {}))))
PYTHON
}

# ==================== BGP PROFILES ====================

# Get VRFs that can be used for leaking (those that have profiles with route_import)
get_leaking_vrfs() {
    python3 << 'PYTHON'
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
import tempfile
import shutil
import os
import glob

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
bgp_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')
host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')

leaking_vrfs = []

try:
    # First, find BGP profiles that have route_import.from_vrf
    if os.path.exists(bgp_file):
        with open(bgp_file, 'r') as f:
            data = yaml.load(f) or {}
            bgp_profiles = data.get('bgp_profiles') or {}
            
            # Find all VRFs mentioned in from_vrf across all profiles
            imported_vrfs = set()
            for profile_name, profile_config in bgp_profiles.items():
                ipv4_af = (profile_config or {}).get('ipv4_unicast_af') or {}
                route_import = ipv4_af.get('route_import') or {}
                from_vrf = route_import.get('from_vrf') or []
                for vrf in from_vrf:
                    imported_vrfs.add(vrf)
            
            # These VRFs can be leaked into
            for vrf_name in sorted(imported_vrfs):
                leaking_vrfs.append({'name': vrf_name})
    
    print(json.dumps({'success': True, 'vrfs': leaking_vrfs}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
}

# Get BGP profiles (filtered - exclude names containing UNDERLAY)
# ==================== VRF MANAGEMENT ====================

# Get available VRFs from all devices
get_available_vrfs() {
    python3 << 'PYTHON'
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
import tempfile
import shutil
import os
import glob

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')

# Only read here: the fast loader, as in get_vrfs
def _load_ro(_path):
    try:
        import yaml as _pyyaml
        class _RoLoader(getattr(_pyyaml, 'CSafeLoader', _pyyaml.SafeLoader)):
            pass
        def _any_tag(_ld, _suffix, _node):
            if isinstance(_node, _pyyaml.MappingNode):
                return _ld.construct_mapping(_node, deep=True)
            if isinstance(_node, _pyyaml.SequenceNode):
                return _ld.construct_sequence(_node, deep=True)
            return _ld.construct_scalar(_node)
        _RoLoader.add_multi_constructor('!', _any_tag)
        with open(_path, 'r') as f:
            return _pyyaml.load(f, Loader=_RoLoader) or {}
    except Exception:
        with open(_path, 'r') as f:
            return yaml.load(f) or {}

# Collect all unique VRFs from all devices
# (host_vars may use either extension; .yaml wins when both exist)
vrfs = {}
parse_errors = {}
seen_hosts = set()

for host_file in glob.glob(os.path.join(host_vars_dir, '*.yaml')) + glob.glob(os.path.join(host_vars_dir, '*.yml')):
    hostname = os.path.basename(host_file).rsplit('.', 1)[0]
    if hostname in seen_hosts:
        continue
    seen_hosts.add(hostname)
    
    try:
        device_vrfs = _load_ro(host_file).get('vrfs') or {}
        if not all(isinstance(_name, str) for _name in device_vrfs):
            # A name such as NO, which PyYAML reads as another type
            with open(host_file, 'r') as f:
                device_vrfs = yaml.load(f).get('vrfs')
        
        for vrf_name, vrf_config in device_vrfs.items():
            vrf_config = vrf_config or {}
            if vrf_name not in vrfs:
                vrfs[vrf_name] = {
                    'name': vrf_name,
                    'l3vni': vrf_config.get('l3vni'),
                    'vxlan_int': vrf_config.get('vxlan_int'),
                    'bgp_profile': (vrf_config.get('bgp') or {}).get('bgp_profile'),
                    'device_count': 0,
                    'devices': []
                }
            vrfs[vrf_name]['device_count'] += 1
            vrfs[vrf_name]['devices'].append(hostname)
    except Exception as e:
        parse_errors[os.path.basename(host_file)] = str(e)

_resp = {
    'success': True,
    'vrfs': list(vrfs.values())
}
if parse_errors:
    _resp['parse_errors'] = parse_errors
    _resp['warning'] = 'Some host_vars files could not be parsed: ' + ', '.join(parse_errors)
print(json.dumps(_resp))
PYTHON
}

# Create VRF in device's host_vars
create_vrf() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

device = data.get('device')
vrf_name = data.get('vrf_name')
l3vni = data.get('l3vni')
vxlan_int = data.get('vxlan_int')
bgp_asn = data.get('bgp_asn')
bgp_profile = data.get('bgp_profile')
leaking_enabled = data.get('leaking_enabled', False)
leak_from_vrf = data.get('leak_from_vrf')

if not device or not vrf_name:
    print(json.dumps({'success': False, 'error': 'Device and VRF name are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(vrf_name)):
    print(json.dumps({'success': False, 'error': 'Invalid VRF name (allowed: letters, digits, _ . -)'}))
    sys.exit(0)

# The role renders the name as an unquoted key: true, null or 123 would be
# quoted here and still reach the device config as a boolean or a number
_name_error = _nfa_yaml11_name_error(vrf_name)
if _name_error:
    print(json.dumps({'success': False, 'error': _name_error}))
    sys.exit(0)

if len(str(vrf_name)) > 15:
    print(json.dumps({'success': False, 'error': f"VRF name '{vrf_name}' has {len(str(vrf_name))} characters; Linux takes 15 at most, as for an interface"}))
    sys.exit(0)

if _v_reserved_vrf(vrf_name):
    print(json.dumps({'success': False, 'error': f"VRF name '{vrf_name}' is reserved (built-in Cumulus Linux VRF); choose another name"}))
    sys.exit(0)

if _v_interface_vrf(vrf_name):
    print(json.dumps({'success': False, 'error': f"VRF name '{vrf_name}' is the name of another interface of the switch; choose another name"}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

if not l3vni:
    print(json.dumps({'success': False, 'error': 'L3VNI is required'}))
    sys.exit(0)

l3vni = _v_int_range(l3vni, 1, 16777215)
if l3vni is None:
    print(json.dumps({'success': False, 'error': 'Invalid L3VNI (must be 1-16777215)'}))
    sys.exit(0)

if bgp_asn:
    bgp_asn = _v_int_range(bgp_asn, 1, 4294967295)
    if bgp_asn is None:
        print(json.dumps({'success': False, 'error': 'Invalid BGP ASN (must be 1-4294967295)'}))
        sys.exit(0)

if vxlan_int in (None, ''):
    vxlan_int = None
else:
    vxlan_int = _v_int_range(vxlan_int, 1, 4094)
    if vxlan_int is None:
        print(json.dumps({'success': False, 'error': 'Invalid VXLAN Interface VLAN (must be 1-4094)'}))
        sys.exit(0)

_unknown = _v_unknown_devices([device])
if _unknown:
    print(json.dumps({'success': False, 'error': f'Unknown device: {_unknown[0]}'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')
host_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yaml')

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    host_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yml')

# Load existing host_vars and check for duplicates BEFORE touching bgp_profiles.yaml
host_data = {}
if os.path.exists(host_file):
    with open(host_file, 'r') as f:
        host_data = yaml.load(f) or {}

# Initialize vrfs if not exists
try:
    _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'vrfs')
except ValueError as e:
    print(json.dumps({'success': False, 'error': str(e)}))
    sys.exit(0)

# Check if VRF already exists
if vrf_name in host_data['vrfs']:
    print(json.dumps({'success': False, 'error': f'VRF {vrf_name} already exists on this device'}))
    sys.exit(0)

_l3vni_error = _vrf_name_taken(os.path.join(ansible_dir, 'inventory'), device, host_data, vrf_name) or _l3vni_conflict_error(os.path.join(ansible_dir, 'inventory'), vrf_name, l3vni)
if not _l3vni_error:
    _group_vxlan_int = _device_vxlan_int(os.path.join(ansible_dir, 'inventory'), device,
                                         _load_group_vxlan_int(os.path.join(ansible_dir, 'inventory')))
    _l3vni_error = _vrf_number_error(_vlan_vni_owners(os.path.join(ansible_dir, 'inventory')), l3vni, vxlan_int,
                                     _group_vxlan_int[0].get(str(vrf_name)))
if _l3vni_error:
    print(json.dumps({'success': False, 'error': _l3vni_error}))
    sys.exit(0)

_vlan_error = _pin_l3vni_vlan(host_data, _group_vxlan_int, vrf_name, vxlan_int)
if _vlan_error:
    print(json.dumps({'success': False, 'error': _vlan_error}))
    sys.exit(0)

# If leaking is enabled, find the appropriate profiles
tenant_profile = None
shared_profile = None
leaking_configured = False
_leak_write = None

if leaking_enabled and leak_from_vrf:
    try:
        with open(bgp_profiles_file, 'r') as f:
            bgp_data = yaml.load(f) or {}
            bgp_profiles = bgp_data.get('bgp_profiles', {})

            # Deterministic tenant/shared profile selection (shared helper,
            # identical to create_vrf_bulk); refuse when more than one shared
            # candidate matches instead of guessing by exclusion.
            tenant_profile, _shared_candidates = _find_leak_profiles(bgp_profiles, leak_from_vrf)
            if len(_shared_candidates) > 1:
                print(json.dumps({'success': False, 'error': 'Ambiguous shared profile for route leaking (' + ', '.join(str(_c) for _c in _shared_candidates) + '); resolve manually in bgp_profiles.yaml'}))
                sys.exit(0)
            shared_profile = _shared_candidates[0] if _shared_candidates else None

            # Update the shared profile to include the new tenant
            if shared_profile and shared_profile in bgp_profiles:
                ipv4_af = bgp_profiles[shared_profile].setdefault('ipv4_unicast_af', {})
                route_import = ipv4_af.setdefault('route_import', {})
                from_vrf_list = route_import.setdefault('from_vrf', [])

                if vrf_name not in from_vrf_list:
                    from_vrf_list.append(vrf_name)
                    # Stage the write; committed together with host_vars below
                    # so a failed host_vars write cannot strand a leak entry
                    # for a VRF that exists nowhere
                    _leak_write = (bgp_data, bgp_profiles_file)
                # Entry present (just added or left over from an earlier
                # attempt) -> leaking IS configured; do not report False
                leaking_configured = True

            # Use tenant_profile if found
            if tenant_profile:
                bgp_profile = tenant_profile

    except Exception as e:
        print(json.dumps({'success': False, 'error': f'Failed to configure leaking: {str(e)}'}))
        sys.exit(0)

# A profile name that is not defined only fails later, in the role preflight
if bgp_profile:
    _no_profile = _profile_missing(bgp_profiles_file, yaml, bgp_profile)
    if _no_profile:
        print(json.dumps({'success': False, 'error': _no_profile}))
        sys.exit(0)

# Create VRF entry
vrf_entry = {
    'l3vni': l3vni,
    'lo': '{{ lo_ip }}'
}

if vxlan_int is not None:
    vrf_entry['vxlan_int'] = vxlan_int

if bgp_asn or bgp_profile:
    vrf_entry['bgp'] = {}
    if bgp_asn:
        vrf_entry['bgp']['asn'] = bgp_asn
    if bgp_profile:
        vrf_entry['bgp']['bgp_profile'] = _nfa_yaml11_ref(yaml, 'bgp_profiles', bgp_profile)

_yaml_set(host_data['vrfs'], vrf_name, vrf_entry)

# Write back: host_vars plus the staged bgp_profiles.yaml leak entry in one
# two-phase commit (both dumps must succeed before either file is renamed)
_target_file = host_file if os.path.exists(host_file) else os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yaml')
_writes = [(host_data, _target_file)]
if _leak_write is not None:
    _writes.append(_leak_write)
_atomic_write_many(yaml, _writes)

result = {'success': True, 'vrf_name': vrf_name}
if leaking_enabled:
    result['leaking_configured'] = leaking_configured
    result['tenant_profile'] = tenant_profile
    result['shared_profile'] = shared_profile
    if not tenant_profile:
        result['warning'] = f'No profile found that imports from {leak_from_vrf}'
_not_checked = [_not_written_note(os.path.join(ansible_dir, 'inventory'), {}, f'L3VNI {l3vni}')]
if _NFA_UNLOADED_VAR_FILES:
    _not_checked.append('Not checked, because the inventory has no such group and Ansible does not load it: ' + _fmt_devices(_NFA_UNLOADED_VAR_FILES) + ' could not be read as YAML')
if any(_not_checked):
    result['warning'] = '; '.join(_w for _w in [result.get('warning')] + _not_checked if _w)

print(json.dumps(result))
PYTHON
}

# Create VRF on multiple devices (bulk)
create_vrf_bulk() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys
import glob

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

devices = data.get('devices', [])
vrf_name = data.get('vrf_name')
l3vni = data.get('l3vni')
vxlan_int = data.get('vxlan_int')
bgp_profile = data.get('bgp_profile', 'OVERLAY_LEAF')
leaking_enabled = data.get('leaking_enabled', False)
leak_from_vrf = data.get('leak_from_vrf')
loopback_ip = data.get('loopback_ip')  # Custom loopback IP with mask

if not devices or not isinstance(devices, list):
    print(json.dumps({'success': False, 'error': 'No devices specified'}))
    sys.exit(0)

if not vrf_name or not l3vni:
    print(json.dumps({'success': False, 'error': 'VRF name and L3VNI are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(vrf_name)):
    print(json.dumps({'success': False, 'error': 'Invalid VRF name (allowed: letters, digits, _ . -)'}))
    sys.exit(0)

# The role renders the name as an unquoted key: true, null or 123 would be
# quoted here and still reach the device config as a boolean or a number
_name_error = _nfa_yaml11_name_error(vrf_name)
if _name_error:
    print(json.dumps({'success': False, 'error': _name_error}))
    sys.exit(0)

if len(str(vrf_name)) > 15:
    print(json.dumps({'success': False, 'error': f"VRF name '{vrf_name}' has {len(str(vrf_name))} characters; Linux takes 15 at most, as for an interface"}))
    sys.exit(0)

if _v_reserved_vrf(vrf_name):
    print(json.dumps({'success': False, 'error': f"VRF name '{vrf_name}' is reserved (built-in Cumulus Linux VRF); choose another name"}))
    sys.exit(0)

if _v_interface_vrf(vrf_name):
    print(json.dumps({'success': False, 'error': f"VRF name '{vrf_name}' is the name of another interface of the switch; choose another name"}))
    sys.exit(0)

for _d in devices:
    if not re.match(r'^[A-Za-z0-9_.-]+$', str(_d)):
        print(json.dumps({'success': False, 'error': f'Invalid device name: {_d}'}))
        sys.exit(0)

l3vni = _v_int_range(l3vni, 1, 16777215)
if l3vni is None:
    print(json.dumps({'success': False, 'error': 'Invalid L3VNI (must be 1-16777215)'}))
    sys.exit(0)

if vxlan_int in (None, ''):
    vxlan_int = None
else:
    vxlan_int = _v_int_range(vxlan_int, 1, 4094)
    if vxlan_int is None:
        print(json.dumps({'success': False, 'error': 'Invalid VXLAN Interface VLAN (must be 1-4094)'}))
        sys.exit(0)

if loopback_ip and _v_ip_interface(loopback_ip) is None:
    print(json.dumps({'success': False, 'error': f'Invalid loopback IP: {loopback_ip}'}))
    sys.exit(0)

_unknown = _v_unknown_devices(devices)
if _unknown:
    print(json.dumps({'success': False, 'error': 'Unknown device(s): ' + ', '.join(str(_n) for _n in _unknown)}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')
bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')

_l3vni_error = _l3vni_conflict_error(os.path.join(ansible_dir, 'inventory'), vrf_name, l3vni)
if not _l3vni_error:
    _group_vxlan_int = _load_group_vxlan_int(os.path.join(ansible_dir, 'inventory'))
    _owners = _vlan_vni_owners(os.path.join(ansible_dir, 'inventory'))
    _l3vni_error = _vrf_number_error(_owners, l3vni, vxlan_int, _group_vxlan_int[0].get(str(vrf_name)))
if _l3vni_error:
    print(json.dumps({'success': False, 'error': _l3vni_error}))
    sys.exit(0)

# Handle leaking profile detection
leaking_configured = False
tenant_profile = None
shared_profile = None
leaking_error = None
_leak_write = None

if leaking_enabled and leak_from_vrf:
    try:
        with open(bgp_profiles_file, 'r') as f:
            bgp_data = yaml.load(f) or {}

        bgp_profiles = bgp_data.get('bgp_profiles', {})

        # Deterministic tenant/shared profile selection (shared helper,
        # identical to single-device create_vrf); refuse when more than one
        # shared candidate matches instead of guessing by exclusion.
        tenant_profile, _shared_candidates = _find_leak_profiles(bgp_profiles, leak_from_vrf)
        if len(_shared_candidates) > 1:
            print(json.dumps({'success': False, 'error': 'Ambiguous shared profile for route leaking (' + ', '.join(str(_c) for _c in _shared_candidates) + '); resolve manually in bgp_profiles.yaml'}))
            sys.exit(0)
        if _shared_candidates:
            shared_profile = _shared_candidates[0]
            # Add new VRF to shared profile's from_vrf list (in memory only;
            # the write is staged until at least one device got the VRF, so a
            # run that creates nothing cannot strand a leak entry)
            ipv4_af = bgp_profiles[shared_profile].setdefault('ipv4_unicast_af', {})
            route_import = ipv4_af.setdefault('route_import', {})
            from_vrf_list = route_import.setdefault('from_vrf', [])
            if vrf_name not in from_vrf_list:
                from_vrf_list.append(vrf_name)
                _leak_write = (bgp_data, bgp_profiles_file)
            else:
                # Already present from an earlier run -> leaking IS configured
                leaking_configured = True

        if tenant_profile:
            bgp_profile = tenant_profile
    except Exception as e:
        leaking_error = str(e)

# A profile name that is not defined only fails later, in the role preflight
if bgp_profile:
    _no_profile = _profile_missing(bgp_profiles_file, yaml, bgp_profile)
    if _no_profile:
        print(json.dumps({'success': False, 'error': _no_profile}))
        sys.exit(0)

# Create VRF entry
vrf_entry = {
    'l3vni': l3vni,
    'lo': loopback_ip if loopback_ip else '{{ lo_ip }}'
}

if vxlan_int is not None:
    vrf_entry['vxlan_int'] = vxlan_int

devices_created = []
devices_skipped = []
device_errors = {}

for device in devices:
    try:
        host_file = os.path.join(host_vars_dir, f'{device}.yaml')
        if not os.path.exists(host_file):
            alt_file = os.path.join(host_vars_dir, f'{device}.yml')
            if os.path.exists(alt_file):
                host_file = alt_file

        # Load host_vars
        host_data = {}
        if os.path.exists(host_file):
            with open(host_file, 'r') as f:
                host_data = yaml.load(f) or {}

        # Get device's BGP ASN
        device_asn = None
        bgp_config = host_data.get('bgp', {})
        if isinstance(bgp_config, dict):
            device_asn = bgp_config.get('asn')

        # Initialize vrfs if not exists
        _new_vrfs = 'vrfs' not in host_data
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'vrfs')

        # Skip devices where this VRF already exists (mirror single-device create_vrf)
        if vrf_name in host_data['vrfs']:
            devices_skipped.append(device)
            continue

        _name_error = _vrf_name_taken(os.path.join(ansible_dir, 'inventory'), device, host_data, vrf_name)
        if _name_error:
            raise ValueError(_name_error)

        _its_vxlan_int = _device_vxlan_int(os.path.join(ansible_dir, 'inventory'), device, _group_vxlan_int)
        _vlan_error = (_vrf_number_error(_owners, l3vni, vxlan_int, _its_vxlan_int[0].get(str(vrf_name)))
                       or _pin_l3vni_vlan(host_data, _its_vxlan_int, vrf_name, vxlan_int))
        if _vlan_error:
            raise ValueError(_vlan_error)

        # Create device-specific VRF entry with its own ASN (nested bgp format, same as create_vrf)
        device_vrf_entry = vrf_entry.copy()
        if device_asn or bgp_profile:
            device_vrf_entry['bgp'] = {}
            if device_asn:
                device_vrf_entry['bgp']['asn'] = device_asn
            if bgp_profile:
                device_vrf_entry['bgp']['bgp_profile'] = _nfa_yaml11_ref(yaml, 'bgp_profiles', bgp_profile)

        # _yaml_set keeps the comment lines that follow the vrfs mapping
        # behind it. A mapping that is new goes in whole: set empty first, it
        # would get those lines between its key and the VRF.
        if _new_vrfs:
            del host_data['vrfs']
            _yaml_set(host_data, 'vrfs', {vrf_name: device_vrf_entry})
        else:
            _yaml_set(host_data['vrfs'], vrf_name, device_vrf_entry)
        
        # Write back
        target_file = host_file if os.path.exists(host_file) else os.path.join(host_vars_dir, f'{device}.yaml')
        _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(target_file), suffix='.tmp')
        _nfa_mode_floor(_tmp_fd, target_file)
        try:
            with os.fdopen(_tmp_fd, 'w') as _tmp_f:
                yaml.dump(host_data, _tmp_f)
            shutil.move(_tmp_path, target_file)
        except:
            if os.path.exists(_tmp_path): os.unlink(_tmp_path)
            raise
        
        devices_created.append(device)
    except Exception as e:
        device_errors[device] = str(e)  # Skip failed devices but report them

# Commit the staged bgp_profiles.yaml leak entry only after the VRF was
# actually created somewhere (dependent shared file goes last, so a device
# loop that fails everywhere cannot strand a leak entry for a missing VRF)
if _leak_write is not None and devices_created:
    try:
        _atomic_write_many(yaml, [_leak_write])
        leaking_configured = True
    except Exception as e:
        leaking_error = str(e)

result = {
    'success': len(devices_created) > 0,
    'vrf_name': vrf_name,
    'devices_created': len(devices_created),
    'devices_list': devices_created,
    'devices_skipped': devices_skipped
}

warnings = []

if device_errors:
    result['device_errors'] = device_errors
if devices_skipped:
    warnings.append('VRF already existed (skipped) on: ' + ', '.join(devices_skipped))
if not devices_created and not devices_skipped:
    result['error'] = 'VRF was not created on any device: ' + '; '.join(f'{d}: {e}' for d, e in device_errors.items())

if leaking_enabled:
    result['leaking_configured'] = leaking_configured
    result['tenant_profile'] = tenant_profile
    result['shared_profile'] = shared_profile
    if leaking_error:
        warnings.append(f'Route-leaking setup failed: {leaking_error}')
    elif not tenant_profile:
        warnings.append(f'No profile found that imports from {leak_from_vrf}')

# Only next to a create that happened: the page shows the warning of a failed
# create in place of its error, and the skipped check matters to no one then
_closed_note = _not_written_note(os.path.join(ansible_dir, 'inventory'), {}, f'L3VNI {l3vni}')
if _closed_note and devices_created:
    warnings.append(_closed_note)
if _NFA_UNLOADED_VAR_FILES and devices_created:
    warnings.append('Not checked, because the inventory has no such group and Ansible does not load it: ' + _fmt_devices(_NFA_UNLOADED_VAR_FILES) + ' could not be read as YAML')
if warnings:
    result['warning'] = '; '.join(warnings)

print(json.dumps(result))
PYTHON
}

# Assign VRFs to device
assign_vrfs() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys
import glob
import copy
import hashlib

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

vrf_names = data.get('vrfs', [])

# Optional: the device each VRF is copied from, and the variant id that
# device was offered with (a definition edited since then is not copied)
_sources = data.get('sources', {})
_sources_named = isinstance(_sources, dict) and all(
    isinstance(_s, str) and re.fullmatch('[A-Za-z0-9_.-]+', _s) for _s in _sources.values())
_source_variants = data.get('source_variants')
if not isinstance(_source_variants, dict):
    _source_variants = {}

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')

class _Refused(Exception):
    pass

# Find VRF configs from other devices
# (host_vars may use either extension; .yaml wins when both exist)
# Every definition is kept, in host name order, so the choice of what to
# copy does not depend on the order the directory lists its files in.
# They are read once for all devices of a request.
all_vrf_configs = {}
_src_files = {}
_src_l3vni_vlan = {}
_harvest_errors = {}
_source_data = {}

def _read_definitions():
    if _src_files:
        return
    _seen_hosts = set()
    for hf in sorted(glob.glob(os.path.join(host_vars_dir, '*.yaml'))) + sorted(glob.glob(os.path.join(host_vars_dir, '*.yml'))):
        _stem = os.path.splitext(os.path.basename(hf))[0]
        if _stem in _seen_hosts:
            continue
        _seen_hosts.add(_stem)
        _src_files[_stem] = hf
        try:
            hd = _read_inventory_yaml(yaml, hf, *vrf_names)
            _src_map = hd.get('vxlan_int')
            for vrf_name, vrf_config in (hd.get('vrfs') or {}).items():
                all_vrf_configs.setdefault(vrf_name, []).append((_stem, vrf_config, set(hd.keys())))
                if hasattr(_src_map, 'get') and _src_map.get(vrf_name) is not None:
                    _src_l3vni_vlan[(_stem, vrf_name)] = _src_map.get(vrf_name)
        except Exception as e:
            _harvest_errors[os.path.basename(hf)] = str(e)

_group_vxlan = []

def _group_mappings():
    # (the vxlan_int mappings of the group files, why they cannot be read)
    if not _group_vxlan:
        try:
            _group_vxlan.append((_load_group_vxlan_int(os.path.join(ansible_dir, 'inventory')), None))
        except Exception as e:
            _group_vxlan.append((None, str(e)))
    return _group_vxlan[0]

def _vrf_strings(_node):
    # Every string scalar below a mapping or list node
    if isinstance(_node, str):
        yield _node
    elif isinstance(_node, dict):
        for _v in _node.values():
            yield from _vrf_strings(_v)
    elif isinstance(_node, list):
        for _v in _node:
            yield from _vrf_strings(_v)

def _vrf_literals(_val):
    # Scalars of a scalar-or-list value that are not Jinja references
    _items = _val if isinstance(_val, list) else [_val]
    return [str(_i) for _i in _items
            if _i is not None and not isinstance(_i, (dict, list))
            and not (isinstance(_i, str) and '{{' in _i)]

def _vrf_copy_blockers(_cfg, _src_vars, _dst_vars, device):
    # Why a VRF stanza of another device cannot be reused on this one:
    # literal addresses and identifiers, neighbors and static routes belong
    # to the source device, and so does a variable that only the source's
    # host_vars define (the render fails on it here).
    _out = []
    if not isinstance(_cfg, dict):
        return _out
    _bgp = _cfg.get('bgp') if isinstance(_cfg.get('bgp'), dict) else {}
    _pic = _bgp.get('bgp_pic') if isinstance(_bgp.get('bgp_pic'), dict) else {}
    for _label, _val in (('lo', _cfg.get('lo')), ('lo_ipv6', _cfg.get('lo_ipv6')),
                         ('rd', _cfg.get('rd')), ('bgp.router_id', _bgp.get('router_id')),
                         ('bgp.rd', _bgp.get('rd')), ('bgp.networks', _bgp.get('networks')),
                         ('bgp.bgp_pic.soo_source', _pic.get('soo_source'))):
        _lit = _vrf_literals(_val)
        if _label in ('rd', 'bgp.rd'):
            # auto and none are keywords of the role, not a value of the
            # source device
            _lit = [_l for _l in _lit if _l not in ('auto', 'none')]
        if _lit:
            _out.append(_label + ' ' + ', '.join(_lit))
    if _bgp.get('peers'):
        _out.append('bgp.peers')
    # The role takes neighbors of one VRF in two more forms: the peer list
    # of a profile peer group, and dynamic-neighbor listen ranges
    _ovr = _bgp.get('peer_group_overrides')
    if isinstance(_ovr, dict) and any(isinstance(_g, dict) and _g.get('peers') for _g in _ovr.values()):
        _out.append('bgp.peer_group_overrides')
    _dyn = _bgp.get('dynamic_neighbor')
    if isinstance(_dyn, dict) and _dyn.get('listen_range'):
        _out.append('bgp.dynamic_neighbor.listen_range')
    if _cfg.get('static_routes'):
        _out.append('static_routes')
    # The two ASN keys are rewritten by _normalize_copied_asn, so they are
    # not probed for variables
    _probe = [_v for _k, _v in _cfg.items() if _k not in ('bgp', 'bgp_asn')]
    _probe.append([_v for _k, _v in _bgp.items() if _k != 'asn'])
    for _n in sorted({_m for _s in _vrf_strings(_probe)
                      for _m in re.findall(r'\{\{\s*([A-Za-z_][A-Za-z0-9_]*)', _s)}):
        if _n in _src_vars and _n not in _dst_vars:
            _out.append('{{ ' + _n + ' }}, which ' + str(device) + ' does not define')
    return _out

def _vrf_asn_neutral(_cfg):
    # Comparison key of a stanza that ignores the ASN (every device has its own)
    _c = json.loads(json.dumps(_cfg, default=str))
    if isinstance(_c, dict):
        _c.pop('bgp_asn', None)
        if isinstance(_c.get('bgp'), dict):
            _c['bgp'].pop('asn', None)
    return json.dumps(_c, sort_keys=True)

def _vrf_variant_key(_vrf, _src, _cfg):
    # What the choice of a device decides: the stanza that is copied and the
    # L3VNI VLAN that is recorded on the target with it. That VLAN is the
    # vxlan_int key of the stanza, unless the device's own vxlan_int mapping
    # lists the VRF with another value: only then it is kept next to the
    # stanza (the second item, else null).
    _vlan = _src_l3vni_vlan.get((_src, _vrf))
    if _vlan == _cfg.get('vxlan_int'):
        _vlan = None
    return (_vrf_asn_neutral(_cfg), json.dumps(_vlan, sort_keys=True, default=str))

def _vrf_variant_id(_key):
    # Names one definition towards the page; it changes when the definition
    # does. A definition whose VLAN is that of its stanza has the id of the
    # stanza alone.
    return hashlib.sha256((_key[0] + ('' if _key[1] == 'null' else ' vxlan_int ' + _key[1])).encode()).hexdigest()[:12]

# The key the L3VNI VLAN of a copy is listed under in 'differs': it is not a
# key of the stanza where the vxlan_int mapping of a device decides it
_VRF_VLAN_KEY = 'L3VNI VLAN (vxlan_int)'

def _vrf_flat(_node, _path=''):
    # (dotted path, key, value) of every value of a stanza. Only non-empty
    # mappings are descended into: a list or an empty mapping is a value.
    for _k, _v in _node.items():
        _p = (_path + '.' if _path else '') + str(_k)
        if isinstance(_v, dict) and _v:
            yield from _vrf_flat(_v, _p)
        else:
            yield _p, _k, _v

def _vrf_names_secret(_key, _v):
    # True when the key, or a key anywhere below it, reads like a credential
    if any(_w in str(_key).lower() for _w in ('password', 'secret', 'token', 'key')):
        return True
    if isinstance(_v, dict):
        return any(_vrf_names_secret(_k, _x) for _k, _x in _v.items())
    if isinstance(_v, list):
        return any(_vrf_names_secret('', _x) for _x in _v)
    return False

def _vrf_source_options(_vrf, _usable_defs):
    # One option per distinct copyable definition (a mapping) of a VRF, with
    # the keys that tell it from the other options. Devices whose stanzas are
    # equal are separate options when the L3VNI VLAN of the copy differs.
    _hosts = {}
    for _src, _cfg in _usable_defs:
        _hosts.setdefault(_vrf_variant_key(_vrf, _src, _cfg), []).append(_src)
    # The VLAN of the copy is listed once the mapping of a device decides
    # it: until then the vxlan_int key of the stanzas says all there is
    _mapped = any(_n[1] != 'null' for _n in _hosts)
    _flat = {}
    for _n in _hosts:
        _c = json.loads(_n[0])
        _flat[_n] = {}
        for _p, _k, _v in _vrf_flat(_c):
            if _vrf_names_secret(_k, _v):
                _text = '(hidden)'
            else:
                _text = _v if isinstance(_v, str) else json.dumps(_v, separators=(',', ':'), sort_keys=True)
            # Compared as JSON text: 1 and true are different values
            _flat[_n][_p] = [json.dumps(_v, sort_keys=True), _text]
        _v = _c.get('vxlan_int') if _n[1] == 'null' else json.loads(_n[1])
        if _mapped and _v is not None:
            _flat[_n][_VRF_VLAN_KEY] = [json.dumps(_v, sort_keys=True),
                                        _v if isinstance(_v, str) else json.dumps(_v, separators=(',', ':'), sort_keys=True)]
    _paths = sorted({_p for _f in _flat.values() for _p in _f
                     if any(_g.get(_p, (None,))[0] != _f[_p][0] for _g in _flat.values())})
    for _p in _paths:
        # Two values that differ in their type only (5120 and '5120') would
        # read alike: at such a key a string is shown as JSON writes it, in
        # quotes. A hidden value stays hidden.
        _read = {}
        for _f in _flat.values():
            if _p in _f and _f[_p][1] != '(hidden)':
                _read.setdefault(_f[_p][1], set()).add(_f[_p][0])
        if any(len(_j) > 1 for _j in _read.values()):
            for _f in _flat.values():
                if _p in _f and _f[_p][1] != '(hidden)' and _f[_p][0][:1] == '"':
                    _f[_p][1] = _f[_p][0]
    _options = [{
        'device': min(_h), 'devices': sorted(_h), 'variant': _vrf_variant_id(_n),
        'differs': [{'key': _p, 'value': _flat[_n][_p][1] if _p in _flat[_n] else None} for _p in _paths],
    } for _n, _h in _hosts.items()]
    return sorted(_options, key=lambda _o: (-len(_o['devices']), _o['device']))

def _assign(device):
    if not device or not vrf_names:
        return {'success': False, 'error': 'Device and VRF names are required'}

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
        return {'success': False, 'error': 'Invalid device name'}

    _unknown = _v_unknown_devices([device])
    if _unknown:
        return {'success': False, 'error': f'Unknown device: {_unknown[0]}'}

    if not _sources_named:
        return {'success': False, 'error': 'sources must map a VRF name to the name of the device to copy it from'}

    host_file = os.path.join(host_vars_dir, f'{device}.yaml')

    # Try .yml if .yaml doesn't exist
    if not os.path.exists(host_file):
        alt_file = os.path.join(host_vars_dir, f'{device}.yml')
        if os.path.exists(alt_file):
            host_file = alt_file

    # Load existing host_vars
    host_data = {}
    if os.path.exists(host_file):
        with open(host_file, 'r') as f:
            host_data = yaml.load(f) or {}

    # Initialize vrfs if not exists
    try:
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'vrfs')
    except ValueError as e:
        return {'success': False, 'error': str(e)}

    _read_definitions()

    # Pick the definition to copy for each requested VRF, or refuse the whole
    # request before anything is written
    _dst_vars = set(host_data.keys())
    _vrf_source = {}
    _vrf_source_host = {}
    _refused = []
    # The refusals a choice of the source device answers: no choice was made, or
    # the chosen device is not what it was when it was offered
    _refused_unchosen = []
    _refused_rechoose = []
    _needs_source = {}
    _not_offered = {}
    for vrf_name in vrf_names:
        if vrf_name in host_data['vrfs']:
            continue
        if vrf_name not in all_vrf_configs:
            # The real VRF definition may live in a host_vars file the harvest
            # loop could not parse
            if _harvest_errors:
                return {
                    'success': False,
                    'error': f'VRF {vrf_name} not found, but some host_vars could not be parsed: ' + ', '.join(_harvest_errors),
                    'parse_errors': _harvest_errors
                }
            # No device defines it (a page that still lists a deleted VRF sends
            # this): an invented stanza would render as an empty VRF on the switch
            return {
                'success': False,
                'error': f'VRF "{vrf_name}" is not defined on any device (it may have been deleted). Reload the page and try again.'
            }
        _name_error = _vrf_name_taken(os.path.join(ansible_dir, 'inventory'), device, host_data, vrf_name)
        if _name_error:
            return {'success': False, 'error': f'Nothing was assigned to {device}. {_name_error}'}
        _usable, _blocked = [], []
        for _src, _cfg, _src_vars in all_vrf_configs[vrf_name]:
            _b = _vrf_copy_blockers(_cfg, _src_vars, _dst_vars, device)
            if _b:
                _blocked.append((_src, _b))
            else:
                _usable.append((_src, _cfg))
        if not _usable:
            _refused.append(f'VRF {vrf_name} holds device-specific values on every device that has it ({_blocked[0][0]}: ' + '; '.join(_blocked[0][1]) + ')')
            continue
        _variants = {}
        for _src, _cfg in _usable:
            _variants.setdefault(_vrf_asn_neutral(_cfg), []).append(_src)
        # A definition that is not a mapping (a valueless 'name:', a list) is a
        # definition of its own, but there is nothing in it this action can copy:
        # it is never offered and cannot be named as the source
        _offer = [(_src, _cfg) for _src, _cfg in _usable if isinstance(_cfg, dict)]
        _chosen = _sources.get(vrf_name)
        _ask = False
        if _chosen is None:
            if len(_variants) == 1:
                # One stanza is copied unasked, as before there was a choice,
                # with the L3VNI VLAN of the first device that has it: devices
                # that differ in that VLAN alone are no reason to ask
                _vrf_source[vrf_name] = _usable[0][1]
                _vrf_source_host[vrf_name] = _usable[0][0]
                continue
            _groups = sorted(sorted(_v) for _v in _variants.values())
            _refused.append(f'VRF {vrf_name} is defined differently on ' + ' and '.join(
                _v[0] + (f' (+{len(_v) - 1} more)' if len(_v) > 1 else '') for _v in _groups))
            if _offer:
                _refused_unchosen.append(_refused[-1])
                _ask = True
        elif _chosen in dict(_blocked):
            # Never copied, also not on request: the values belong to that device
            _refused.append(f'VRF {vrf_name} on {_chosen} holds device-specific values (' + '; '.join(dict(_blocked)[_chosen]) + f') and cannot be copied to {device}')
        elif _chosen not in dict(_usable):
            _refused.append(f'VRF {vrf_name}: {_chosen} does not define it (the inventory may have changed). Choose the device again.')
            _refused_rechoose.append(_refused[-1])
            _ask = True
        elif _chosen not in dict(_offer):
            _refused.append(f'VRF {vrf_name} on {_chosen} is not a mapping and cannot be copied to {device}')
        elif _source_variants.get(vrf_name) not in (None, _vrf_variant_id(_vrf_variant_key(vrf_name, _chosen, dict(_usable)[_chosen]))):
            _refused.append(f'VRF {vrf_name} on {_chosen} was changed after the choice was offered. Choose the device again.')
            _refused_rechoose.append(_refused[-1])
            _ask = True
        else:
            # The stanza of the chosen device itself, not that of the first
            # device with an equal definition: its L3VNI VLAN follows it
            _vrf_source[vrf_name] = dict(_usable)[_chosen]
            _vrf_source_host[vrf_name] = _chosen
        if _ask and len(_variants) > 1 and _offer:
            _needs_source[vrf_name] = _vrf_source_options(vrf_name, _offer)
            _unread = [(_src, ['the definition is not a mapping']) for _src, _cfg in _usable if not isinstance(_cfg, dict)]
            if _blocked or _unread:
                _not_offered[vrf_name] = [{'device': _src, 'reasons': _b} for _src, _b in sorted(_blocked + _unread)]
    if _refused:
        # A page that cannot ask shows only this text, so it says what to do
        _error = f'Nothing was assigned to {device}.'
        if _refused_unchosen:
            _error += ' ' + '; '.join(_t + ': choose the device to copy it from' for _t in _refused_unchosen) + ' (reload this page if it does not ask).'
        if _refused_rechoose:
            _error += ' ' + ' '.join(_refused_rechoose)
        _refused_values = [_t for _t in _refused if _t not in _refused_unchosen and _t not in _refused_rechoose]
        if _refused_values:
            _error += ' ' + '; '.join(_refused_values) + f'. Add the VRF to {os.path.basename(host_file)} in Fabric Editor with the values of this device.'
        _answer = {'success': False, 'error': _error, 'refused': _refused}
        if _needs_source:
            _answer['needs_source'] = _needs_source
            if _not_offered:
                _answer['not_offered'] = _not_offered
        return _answer

    # Get this device's own BGP ASN. Some projects store it as a top-level 'bgp_asn'
    # key and references it inside vrfs as the portable '{{ bgp_asn }}' string,
    # so read that key first (with a legacy nested bgp.asn fallback).
    device_asn = host_data.get('bgp_asn')
    if device_asn is None:
        bgp_config = host_data.get('bgp', {})
        if isinstance(bgp_config, dict):
            device_asn = bgp_config.get('asn')

    def _normalize_copied_asn(container, key):
        # Keep the portable '{{ bgp_asn }}' reference verbatim (it resolves to this
        # device's own bgp_asn); substitute a concrete ASN for a copied literal;
        # drop it only when this device has no ASN so the template's
        # 'asn is defined' gate stays false instead of inheriting the source's ASN.
        cur = container.get(key)
        # Only the exact reference is portable: another variable such as
        # '{{ bgp_asn_tenant6 }}' belongs to the source device's host_vars
        if isinstance(cur, str) and re.fullmatch(r'\{\{\s*bgp_asn\s*\}\}', cur.strip()):
            # The reference resolves only where the bgp_asn variable exists: a
            # device that has just the legacy bgp.asn key gets that ASN written
            if host_data.get('bgp_asn') is None:
                if device_asn is None:
                    _yaml_del(container, key)
                else:
                    container[key] = device_asn
        elif device_asn is not None:
            container[key] = device_asn
        else:
            _yaml_del(container, key)

    def _asn_elsewhere(_vrf, _key):
        # The copy on a device without an ASN has lost the key, and the first
        # device by name may be one of those: another one with an otherwise
        # equal definition still has it
        _same = _vrf_asn_neutral(_vrf_source[_vrf])
        for _src, _cfg, _vars in all_vrf_configs[_vrf]:
            _part = _cfg.get('bgp') if _key == 'asn' and isinstance(_cfg, dict) else _cfg
            if isinstance(_part, dict) and _part.get(_key) is not None and _vrf_asn_neutral(_cfg) == _same:
                return _part[_key]
        return None

    def _source_stanza(_vrf):
        # The stanza as its file has it, with its quotes and comments: the
        # definitions above were read as plain values
        _src = _vrf_source_host[_vrf]
        if _src not in _source_data:
            try:
                with open(_src_files[_src], 'r') as f:
                    _source_data[_src] = yaml.load(f)['vrfs']
            except Exception:
                # A repeated key: Ansible reads this file, the loader does not
                _source_data[_src] = {}
        if _vrf not in _source_data[_src] and 'ANSIBLE_VAULT;' in json.dumps(_vrf_source[_vrf], default=str):
            # As a plain value it has lost its tag, and Ansible would not decrypt it
            raise _Refused(f'Nothing was assigned to {device}. VRF {_vrf} on {_src} holds a vault value, '
                           f'and {os.path.basename(_src_files[_src])} repeats a key. Remove the repeated key first.')
        return _source_data[_src].get(_vrf, _vrf_source[_vrf])

    # Add VRFs
    added = []
    for vrf_name in vrf_names:
        if vrf_name not in host_data['vrfs']:
            if vrf_name in _vrf_source:
                try:
                    vrf_config = copy.deepcopy(_source_stanza(vrf_name))
                except _Refused as e:
                    return {'success': False, 'error': str(e)}
                # Don't copy the source device's ASN; use this device's own or omit
                _places = [(_part, _key) for _part, _key in ((vrf_config, 'bgp_asn'), (vrf_config.get('bgp'), 'asn'))
                           if isinstance(_part, dict)]
                _lost = device_asn is not None and not any(_key in _part for _part, _key in _places)
                for _part, _key in _places:
                    if _key not in _part:
                        _asn = _asn_elsewhere(vrf_name, _key) if _lost else None
                        if _asn is None:
                            continue
                        _yaml_set(_part, _key, _asn)
                    _normalize_copied_asn(_part, _key)
                # Only the stanza is copied: the comment lines that follow it in
                # the source file introduce what comes next there. _yaml_set
                # keeps the lines that follow the vrfs of this device behind them.
                try:
                    _yaml_tail_take({vrf_name: vrf_config}, vrf_name)
                except Exception:
                    pass
                _yaml_set(host_data['vrfs'], vrf_name, vrf_config)
                added.append(vrf_name)

    # The role renders the L3VNI VLAN of a VRF only from the top-level vxlan_int
    # mapping, so the VLAN the source device renders (its own mapping entry, else
    # the vxlan_int key of the copied stanza) is recorded there, as Create VRF
    # does. All stanzas are in place first: a mapping that is new on this device
    # hides the group one, and carries over the entries of every VRF it has.
    _group_vxlan_int, _group_vxlan_error = _group_mappings()
    _group_vxlan_int = _device_vxlan_int(os.path.join(ansible_dir, 'inventory'), device, _group_vxlan_int)
    _vlan_error = None
    # What helps when the VLAN cannot be recorded: there is no VLAN field to
    # leave empty here, as there is in Create VRF
    _or_else = ', then assign the VRF again'
    for vrf_name in added:
        _src_host = _vrf_source_host[vrf_name]
        _l3_vlan = _src_l3vni_vlan.get((_src_host, vrf_name))
        if _l3_vlan is None:
            _l3_vlan = host_data['vrfs'][vrf_name].get('vxlan_int')
        if _l3_vlan in (None, ''):
            continue
        _vlan = _v_int_range(_l3_vlan, 1, 4094)
        if _vlan is None:
            _vlan_error = f'vxlan_int {_l3_vlan} on {_src_host} is not a VLAN id (1-4094). Correct it there first'
        elif _group_vxlan_int is None:
            _vlan_error = f'the vxlan_int mappings in group_vars could not be read ({_group_vxlan_error}). Fix that file first'
        else:
            # The VLAN of this VRF is given, whatever the group mappings say
            _vlan_error = _pin_l3vni_vlan(
                host_data, (_group_vxlan_int[0], _group_vxlan_int[1] - {str(vrf_name)}), vrf_name, _vlan, _or_else)
        if _vlan_error:
            break
    if not _vlan_error and _group_vxlan_int is not None:
        # A VRF without a VLAN of its own renders the group entry everywhere
        # else. A mapping on this device hides that entry, so it is copied in.
        # An entry the device already has for the VRF stays as it is.
        for vrf_name in added:
            _host_map = host_data.get('vxlan_int')
            if 'vxlan_int' not in host_data or _group_vxlan_int[0].get(str(vrf_name)) is None:
                continue
            if hasattr(_host_map, 'keys') and str(vrf_name) in [str(_k) for _k in _host_map.keys()]:
                continue
            _vlan_error = _pin_l3vni_vlan(host_data, _group_vxlan_int, vrf_name, None, _or_else)
            if _vlan_error:
                break
    if added and not _vlan_error:
        _l3_map = host_data.get('vxlan_int') if 'vxlan_int' in host_data else (_group_vxlan_int or ({},))[0]
        _server_vlans = _device_vlan_ids(os.path.join(ansible_dir, 'inventory'), yaml, host_data, device)
        for vrf_name in added if hasattr(_l3_map, 'get') else ():
            if _v_int_range(_l3_map.get(vrf_name), 1, 4094) in _server_vlans:
                _vlan_error = f'VLAN {_l3_map.get(vrf_name)} is a VLAN for servers there'
                break
    if _vlan_error:
        return {
            'success': False,
            'error': f'Nothing was assigned to {device}. VRF {vrf_name} cannot get its L3VNI VLAN on this device: {_vlan_error}'
        }

    # Write back
    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(host_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, host_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            yaml.dump(host_data, _tmp_f)
        shutil.move(_tmp_path, host_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise

    _answer = {'success': True, 'added': added}
    if 'sources' in data:
        # Only a caller that knows about the choice is told where each VRF came from
        _answer['copied_from'] = {_name: _vrf_source_host[_name] for _name in added}
    return _answer

if isinstance(data.get('devices'), list):
    # Before anything is written: a first device that is refused early leaves
    # the reading to the workers, which would then copy each other's copies
    _read_definitions()
print(json.dumps(_v_each_device(data, _assign)))
PYTHON
}

# Unassign VRF from device
unassign_vrf() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

device = data.get('device')
vrf_name = data.get('vrf')

if not device or not vrf_name:
    print(json.dumps({'success': False, 'error': 'Device and VRF name are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

if vrf_name == 'default':
    print(json.dumps({'success': False, 'error': 'Cannot remove default VRF'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')
bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')
host_file = os.path.join(host_vars_dir, f'{device}.yaml')

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    alt_file = os.path.join(host_vars_dir, f'{device}.yml')
    if os.path.exists(alt_file):
        host_file = alt_file

if not os.path.exists(host_file):
    print(json.dumps({'success': False, 'error': 'Host vars file not found'}))
    sys.exit(0)

_taken = _not_the_file_of_ansible(os.path.dirname(host_vars_dir), device, f'VRF {vrf_name}', 'Remove')
if _taken:
    print(json.dumps({'success': False, 'error': _taken + '. Nothing was changed'}))
    sys.exit(0)

# Load host_vars
with open(host_file, 'r') as f:
    host_data = yaml.load(f) or {}

if 'vrfs' not in host_data or vrf_name not in host_data['vrfs']:
    print(json.dumps({'success': False, 'error': f'VRF {vrf_name} not found in device config'}))
    sys.exit(0)

# Refuse while the device still uses the VRF: the role preflight rejects a
# host whose interfaces, SVIs or DHCP entries name a VRF it does not define,
# so the removal would block every later generate/diff/deploy of the device.
in_use = _scan_vrf_refs(os.path.join(ansible_dir, 'inventory'), yaml, vrf_name, device)
if in_use:
    print(json.dumps({
        'success': False,
        'error': f'Cannot remove VRF {vrf_name} from {device}: it is still referenced by '
                 + '; '.join(r['ref'] for r in in_use)
                 + '. Remove these references first, then remove the VRF.',
        'in_use': in_use
    }))
    sys.exit(0)

# Remove VRF, and the L3VNI VLAN entry NFA recorded for it
try:
    _group_vxlan_int = _load_group_vxlan_int(os.path.join(ansible_dir, 'inventory'))
except Exception:
    _group_vxlan_int = None
_unpin_l3vni_vlan(host_data, _group_vxlan_int, vrf_name, [
    _v for _d, _v in _l3vni_vlan_by_device(os.path.join(ansible_dir, 'inventory'), vrf_name).items() if _d != device])
# _yaml_drop leaves the comment lines of the other VRFs in front of them
_yaml_drop(host_data, 'vrfs', [vrf_name])

# Write back host_vars
_tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(host_file), suffix='.tmp')
_nfa_mode_floor(_tmp_fd, host_file)
try:
    with os.fdopen(_tmp_fd, 'w') as _tmp_f:
        yaml.dump(host_data, _tmp_f)
    shutil.move(_tmp_path, host_file)
except:
    if os.path.exists(_tmp_path): os.unlink(_tmp_path)
    raise

# Check if any other devices still have this VRF. group_vars can also
# define vrfs (same coverage as the shared ref scanners): a group-level
# definition keeps the VRF alive, so it must block the leak cleanup too.
inventory_base = os.path.join(ansible_dir, 'inventory')
remaining_devices = 0
group_vars_refs = []
for hf in _iter_inventory_var_files(inventory_base):
    try:
        hd = _read_inventory_yaml(yaml, hf, vrf_name)
        if hasattr(hd, 'get') and vrf_name in (hd.get('vrfs') or {}):
            if os.path.dirname(hf) == host_vars_dir:
                remaining_devices += 1
            else:
                group_vars_refs.append(os.path.relpath(hf, inventory_base))
    except:
        pass

# Only remove VRF from bgp_profiles.yaml if this was the LAST device
# and no group_vars file still defines the VRF
leaking_removed = False
_leak_cleanup_error = None
if remaining_devices == 0 and not group_vars_refs:
    try:
        if os.path.exists(bgp_profiles_file):
            with open(bgp_profiles_file, 'r') as f:
                bgp_data = yaml.load(f) or {}
            
            bgp_profiles = bgp_data.get('bgp_profiles') if hasattr(bgp_data, 'get') else None
            modified = False
            
            # A profile or stanza that is empty (route_import: with nothing
            # under it) holds no reference: it is skipped, so the profiles
            # after it are still looked at
            for profile_name, profile_config in (bgp_profiles.items() if hasattr(bgp_profiles, 'items') else ()):
                ipv4_af = profile_config.get('ipv4_unicast_af') if hasattr(profile_config, 'get') else None
                route_import = ipv4_af.get('route_import') if hasattr(ipv4_af, 'get') else None
                from_vrf_list = route_import.get('from_vrf') if hasattr(route_import, 'get') else None
                
                if isinstance(from_vrf_list, list) and vrf_name in from_vrf_list:
                    if _yaml_anchored(from_vrf_list) or 'from_vrf' not in _yaml_own_keys(route_import):
                        # A list that other places share, through an anchor or
                        # a merge key, is edited in place: the VRF leaves every
                        # use of it and the anchor stays in the file
                        while vrf_name in from_vrf_list:
                            from_vrf_list.remove(vrf_name)
                    else:
                        # A comment on the key line of a list whose entries
                        # start at the column of the key (where ruamel writes
                        # them) leaves an empty list of lines on the key, and
                        # the emptied list is then written without the line
                        # break after it
                        _slots = route_import.ca.items.get('from_vrf')
                        if _slots and len(_slots) > 3 and _slots[3] == []:
                            _slots[3] = None
                        # _yaml_keep writes a list this empties as a plain [] next to
                        # its key: a comment or blank line under from_vrf: would else
                        # put [] at column 0, which no YAML reader parses
                        _yaml_keep(route_import, 'from_vrf', [_v for _v in from_vrf_list if _v != vrf_name])
                    modified = True
                    leaking_removed = True
            
            if modified:
                # Read back before it replaces the file every host loads
                _atomic_write_many(yaml, [(bgp_data, bgp_profiles_file)])
    except Exception as e:
        # Surface the failure instead of silently leaving a stale
        # from_vrf leak entry behind (mirrors delete_vrf_global's file_errors)
        _leak_cleanup_error = str(e)
        # Nothing was written, so the removal done in memory is not reported
        leaking_removed = False

result = {'success': True, 'leaking_removed': leaking_removed, 'remaining_devices': remaining_devices}
if group_vars_refs:
    result['group_vars_definitions'] = group_vars_refs
    result['warning'] = 'VRF is still defined in ' + ', '.join(group_vars_refs) + ', which this did not change; leaking references were kept.'
if _leak_cleanup_error:
    result['leaking_cleanup_failed'] = True
    result['warning'] = f'leak cleanup failed: {_leak_cleanup_error}'
print(json.dumps(result))
PYTHON
}

# Delete VRF globally (from all devices)
delete_vrf_global() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys
import glob

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

vrf_name = data.get('vrf_name')

if not vrf_name:
    print(json.dumps({'success': False, 'error': 'VRF name is required'}))
    sys.exit(0)

if vrf_name == 'default':
    print(json.dumps({'success': False, 'error': 'Cannot delete default VRF'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')
bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')

devices_updated = []
file_errors = {}

# Refuse, before any file is touched, while a device that carries the VRF
# still uses it: the role preflight rejects a host whose interfaces, SVIs or
# DHCP entries name a VRF it does not define.
in_use = _scan_vrf_refs(os.path.join(ansible_dir, 'inventory'), yaml, vrf_name)
if in_use:
    _ref_devices = sorted(set(r['device'] for r in in_use))
    print(json.dumps({
        'success': False,
        'error': f'Cannot delete VRF {vrf_name}: it is still referenced on {len(_ref_devices)} device(s). '
                 'Remove these references first, then delete the VRF.',
        'in_use': in_use
    }))
    sys.exit(0)

# Remove VRF from all host_vars files, with the L3VNI VLAN entry NFA
# recorded for it
try:
    _group_vxlan_int = _load_group_vxlan_int(os.path.join(ansible_dir, 'inventory'))
except Exception:
    _group_vxlan_int = None
# Read before the first file changes: what the other devices map the VRF to
_l3vni_vlans = _l3vni_vlan_by_device(os.path.join(ansible_dir, 'inventory'), vrf_name)
for host_file in glob.glob(os.path.join(host_vars_dir, '*.yaml')) + glob.glob(os.path.join(host_vars_dir, '*.yml')):
    try:
        host_data = _load_if_named(yaml, host_file, vrf_name)

        if 'vrfs' in host_data and vrf_name in host_data['vrfs']:
            _this = os.path.basename(host_file).rsplit('.', 1)[0]
            _unpin_l3vni_vlan(host_data, _group_vxlan_int, vrf_name,
                              [_v for _d, _v in _l3vni_vlans.items() if _d != _this])
            # _yaml_drop leaves the comment lines of the other VRFs in front of them
            _yaml_drop(host_data, 'vrfs', [vrf_name])
            _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(host_file), suffix='.tmp')
            _nfa_mode_floor(_tmp_fd, host_file)
            try:
                with os.fdopen(_tmp_fd, 'w') as _tmp_f:
                    yaml.dump(host_data, _tmp_f)
                shutil.move(_tmp_path, host_file)
            except:
                if os.path.exists(_tmp_path): os.unlink(_tmp_path)
                raise
            hostname = os.path.basename(host_file).rsplit('.', 1)[0]
            devices_updated.append(hostname)
    except Exception as e:
        file_errors[os.path.basename(host_file)] = str(e)

# group_vars can also define vrfs (same coverage as the shared ref
# scanners): a group-level definition keeps the VRF alive, so the from_vrf
# leak entries must be kept and the untouched files surfaced instead.
inventory_base = os.path.join(ansible_dir, 'inventory')
group_vars_refs = []
for gv in _iter_inventory_var_files(inventory_base):
    # Done above; a device can have its variables in <device>.json or <device> as well
    if os.path.dirname(gv) == host_vars_dir and gv.endswith(('.yaml', '.yml')):
        continue
    try:
        with open(gv, 'r') as f:
            gd = yaml.load(f) or {}
        if hasattr(gd, 'get') and vrf_name in (gd.get('vrfs') or {}):
            group_vars_refs.append(os.path.relpath(gv, inventory_base))
    except:
        pass

# Remove VRF from bgp_profiles.yaml (leaking references)
leaking_removed = False
try:
    if not group_vars_refs and os.path.exists(bgp_profiles_file):
        with open(bgp_profiles_file, 'r') as f:
            bgp_data = yaml.load(f) or {}

        bgp_profiles = bgp_data.get('bgp_profiles') if hasattr(bgp_data, 'get') else None
        modified = False

        # A profile or stanza that is empty (route_import: with nothing under
        # it) holds no reference: it is skipped, so the profiles after it
        # are still looked at
        for profile_name, profile_config in (bgp_profiles.items() if hasattr(bgp_profiles, 'items') else ()):
            ipv4_af = profile_config.get('ipv4_unicast_af') if hasattr(profile_config, 'get') else None
            route_import = ipv4_af.get('route_import') if hasattr(ipv4_af, 'get') else None
            from_vrf_list = route_import.get('from_vrf') if hasattr(route_import, 'get') else None

            if isinstance(from_vrf_list, list) and vrf_name in from_vrf_list:
                if _yaml_anchored(from_vrf_list) or 'from_vrf' not in _yaml_own_keys(route_import):
                    # A list that other places share, through an anchor or a
                    # merge key, is edited in place: the VRF leaves every use
                    # of it and the anchor stays in the file
                    while vrf_name in from_vrf_list:
                        from_vrf_list.remove(vrf_name)
                else:
                    # A comment on the key line of a list whose entries start
                    # at the column of the key (where ruamel writes them)
                    # leaves an empty list of lines on the key, and the emptied
                    # list is then written without the line break after it
                    _slots = route_import.ca.items.get('from_vrf')
                    if _slots and len(_slots) > 3 and _slots[3] == []:
                        _slots[3] = None
                    # _yaml_keep writes a list this empties as a plain [] next to its
                    # key: a comment or blank line under from_vrf: would else put []
                    # at column 0, which no YAML reader parses
                    _yaml_keep(route_import, 'from_vrf', [_v for _v in from_vrf_list if _v != vrf_name])
                modified = True
                leaking_removed = True

        if modified:
            # Read back before it replaces the file every host loads
            _atomic_write_many(yaml, [(bgp_data, bgp_profiles_file)])
except Exception as e:
    file_errors['bgp_profiles.yaml'] = str(e)
    # Nothing was written, so the removal done in memory is not reported
    leaking_removed = False

result = {
    'success': not file_errors,
    'devices_updated': devices_updated,
    'leaking_removed': leaking_removed
}
if group_vars_refs:
    result['group_vars_definitions'] = group_vars_refs
    result['warning'] = 'VRF is still defined in ' + ', '.join(group_vars_refs) + ', which this did not change; leaking references were kept.'
if file_errors:
    result['file_errors'] = file_errors
    result['error'] = 'Some files failed to update: ' + ', '.join(file_errors.keys())

print(json.dumps(result))
PYTHON
}

# Get VRF report - VRFs with device assignments
get_vrf_report() {
    python3 << PYTHON
$NFA_REF_SCAN_DEF
import json
import yaml  # PyYAML - faster for read-only operations
import os
import glob
import sys

# The safe loader, which also takes the tags Ansible adds (!vault, !unsafe):
# the plain one rejects a file with such a value as a whole, which would hide
# the device from every row although Ansible and the write path read the file
class _ReportLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    pass

def _any_tag(_ld, _suffix, _node):
    if isinstance(_node, yaml.MappingNode):
        return _ld.construct_mapping(_node, deep=True)
    if isinstance(_node, yaml.SequenceNode):
        return _ld.construct_sequence(_node, deep=True)
    return _ld.construct_scalar(_node)

_ReportLoader.add_multi_constructor('!', _any_tag)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')

# Collect all VRFs from all devices
# (host_vars may use either extension; .yaml wins when both exist)
vrfs = {}
unique_devices = set()
parse_errors = {}
seen_hosts = set()

# Group-level VRF -> L3VNI VLAN mappings (top-level vxlan_int). Any
# group_vars file can carry one, and for a host Ansible lets a single one win
# as a whole. NFA resolves neither group membership nor group precedence, so
# a group value is reported only when a mapping reaches every host
# (group_vars/all) and every mapping names the same VLAN for the VRF. The
# report still answers when a file is missing or cannot be parsed.
# This report counts what the devices have in files of their own. The VRFs in
# the file of a group are named beside it: {file: VRFs}
group_maps = []
group_vrfs = {}
_for_all = False
_group_dir = os.path.join(ansible_dir, 'inventory', 'group_vars')
for _group_file in (glob.glob(os.path.join(_group_dir, '**', '*.yaml'), recursive=True)
                    + glob.glob(os.path.join(_group_dir, '**', '*.yml'), recursive=True)):
    try:
        with open(_group_file, 'r') as f:
            _group_cfg = yaml.load(f, Loader=_ReportLoader) or {}
        if isinstance(_group_cfg.get('vxlan_int'), dict):
            group_maps.append(_group_cfg['vxlan_int'])
            _for_all = _for_all or os.path.relpath(_group_file, _group_dir).split(os.sep)[0] in ('all', 'all.yaml', 'all.yml')
        if isinstance(_group_cfg.get('vrfs'), dict) and _group_cfg['vrfs']:
            group_vrfs[os.path.relpath(_group_file, os.path.dirname(_group_dir))] = sorted(map(str, _group_cfg['vrfs']))
    except Exception:
        continue
group_vxlan_int = {}
if _for_all:
    for _group_map in group_maps:
        for _gname, _gvlan in _group_map.items():
            if len(set(str(_m.get(_gname)) for _m in group_maps)) == 1:
                group_vxlan_int[_gname] = _gvlan
# The per-VRF key vrfs.<vrf>.vxlan_int is what an inventory without any
# vxlan_int mapping uses. Next to a mapping, roles/nvue_yaml does not render
# it, so the devices that have only that key are reported for the page to mark.
_mapping_style = bool(group_maps)

def _devices():
    for host_file in glob.glob(os.path.join(host_vars_dir, '*.yaml')) + glob.glob(os.path.join(host_vars_dir, '*.yml')):
        hostname = os.path.basename(host_file).rsplit('.', 1)[0]
        if hostname not in seen_hosts:
            seen_hosts.add(hostname)
            yield hostname, host_file, None
    # Those with a folder of their own
    for hostname, host_data in _other_devices(os.path.dirname(host_vars_dir), seen_hosts):
        yield hostname, hostname, host_data

for hostname, host_file, host_data in _devices():
    try:
        if host_data is None:
            with open(host_file, 'r') as f:
                host_data = yaml.load(f, Loader=_ReportLoader)
        if host_data:
            # An empty vrfs key (vrfs:) is a device without VRFs
            device_vrfs = host_data.get('vrfs') or {}
            
            if device_vrfs:
                unique_devices.add(hostname)

            # A host-level vxlan_int (even an empty one) replaces the group
            # mapping as a whole; the role reads only the one that wins
            if 'vxlan_int' in host_data:
                host_vxlan_int = host_data['vxlan_int'] if isinstance(host_data['vxlan_int'], dict) else {}
                _mapping_style = True
            else:
                host_vxlan_int = group_vxlan_int
            
            for vrf_name, vrf_config in device_vrfs.items():
                # A VRF key without a body (vrfs: {name: }) still names the VRF
                _cfg = vrf_config if isinstance(vrf_config, dict) else {}
                _bgp = _cfg.get('bgp')
                if vrf_name not in vrfs:
                    vrfs[vrf_name] = {
                        'name': vrf_name,
                        'l3vni': None,
                        'l3vni_devices': {},
                        'vxlan_int': None,
                        'vxlan_int_devices': {},
                        'vxlan_int_vrf_key_only': [],
                        'bgp_profile': _bgp.get('bgp_profile') if isinstance(_bgp, dict) else None,
                        'devices': []
                    }
                else:
                    # A row started by a host that has the VRF without a body
                    # (or without this key) takes it from the first device
                    # that has it
                    if vrfs[vrf_name]['bgp_profile'] is None and isinstance(_bgp, dict):
                        vrfs[vrf_name]['bgp_profile'] = _bgp.get('bgp_profile')
                vrfs[vrf_name]['devices'].append(hostname)
                if _cfg.get('l3vni'):
                    vrfs[vrf_name]['l3vni_devices'].setdefault(str(_cfg['l3vni']), []).append(hostname)

                # L3VNI VLAN of the VRF on this device: the mapping, which the
                # role renders for a non-default VRF with an l3vni, else the
                # per-VRF key
                _vx = None
                if vrf_name != 'default' and _cfg.get('l3vni') is not None:
                    _vx = host_vxlan_int.get(vrf_name)
                _key_only = _vx is None
                if _key_only:
                    _vx = _cfg.get('vxlan_int')
                if _vx is not None and _vx != '':
                    vrfs[vrf_name]['vxlan_int_devices'].setdefault(str(_vx), []).append(hostname)
                    if _key_only:
                        vrfs[vrf_name]['vxlan_int_vrf_key_only'].append(hostname)
    except Exception as e:
        parse_errors[os.path.basename(host_file)] = str(e)

# vxlan_int stays a single value only when every device that has one agrees;
# l3vni is the one of the most devices
for _vrf in vrfs.values():
    _vrf['devices'].sort()
    for _devs in _vrf['l3vni_devices'].values():
        _devs.sort()
    if _vrf['l3vni_devices']:
        _vni = min(_vrf['l3vni_devices'], key=lambda _v: (-len(_vrf['l3vni_devices'][_v]), _v))
        _vrf['l3vni'] = int(_vni) if _vni.isdigit() else _vni
    for _devs in _vrf['vxlan_int_devices'].values():
        _devs.sort()
    _vrf['vxlan_int_vrf_key_only'] = sorted(_vrf['vxlan_int_vrf_key_only']) if _mapping_style else []
    if len(_vrf['vxlan_int_devices']) == 1:
        _only = next(iter(_vrf['vxlan_int_devices']))
        _vrf['vxlan_int'] = int(_only) if _only.isdigit() else _only

_resp = {
    'success': True,
    'vrfs': vrfs,
    'group_vrfs': group_vrfs,
    'device_count': len(unique_devices)
}
if parse_errors:
    _resp['parse_errors'] = parse_errors
    _resp['warning'] = 'Some host_vars files could not be parsed: ' + ', '.join(parse_errors)
print(json.dumps(_resp))
PYTHON
}

# Get VLAN report - VLANs with device assignments
get_vlan_report() {
    python3 << PYTHON
$NFA_REF_SCAN_DEF
import json
import hashlib
import io
import yaml  # PyYAML - faster for read-only operations
import os
import glob
import sys

sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import filled
except ModuleNotFoundError:
    from nfa.fabric_inventory import filled

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
inventory_base = os.path.join(ansible_dir, 'inventory')
vlan_file = os.path.join(inventory_base, 'group_vars', 'all', 'vlan_profiles.yaml')
host_vars_dir = os.path.join(inventory_base, 'host_vars')

# Load VLAN profiles
vlan_profiles = {}
vrfs = set()
# sha256 of the bytes parsed below; the Edit VLAN form posts it back as
# expected_revision
vlan_profiles_revision = ''

if os.path.exists(vlan_file):
    with open(vlan_file, 'rb') as f:
        vlan_raw = f.read()
        vlan_profiles_revision = hashlib.sha256(vlan_raw).hexdigest()
        # A stream that carries the file name, so that a YAML error (it ends
        # up in the web server's error log) names the file, not "<byte string>"
        vlan_stream = io.BytesIO(vlan_raw)
        vlan_stream.name = vlan_file
        data = filled(yaml.load(vlan_stream, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)) or {})
        vlan_profiles = data.get('vlan_profiles', {})

# Collect VRFs from VLAN profiles
for vlan_name, vlan_data in vlan_profiles.items():
    if vlan_data and vlan_data.get('vlans'):
        for vid, vinfo in vlan_data['vlans'].items():
            if vinfo and vinfo.get('vrf'):
                vrfs.add(vinfo['vrf'])

# Build VLAN to device mapping and collect unique devices
vlan_device_map = {vlan_name: [] for vlan_name in vlan_profiles.keys()}
unique_devices = set()
host_vlans = []
parse_errors = {}
seen_hosts = set()

def _count_vlans(hostname, host_data):
    # From its own file or from its groups
    vlan_templates = _host_var(inventory_base, hostname, host_data, 'vlan_templates')
    if not isinstance(vlan_templates, list):
        vlan_templates = []

    if vlan_templates:
        unique_devices.add(hostname)

    # Host-local VLANs (vlan_unique) are rendered by the role like
    # profile VLANs but exist in this host file only
    vlan_unique = host_data.get('vlan_unique')
    if isinstance(vlan_unique, dict):
        for group_name, group in vlan_unique.items():
            group_vlans = group.get('vlans') if isinstance(group, dict) else None
            if not isinstance(group_vlans, dict):
                continue
            for vid, vinfo in group_vlans.items():
                if not isinstance(vinfo, dict):
                    vinfo = {}
                host_vlans.append({
                    'device': hostname,
                    'group': str(group_name),
                    'vlan_id': str(vid),
                    'description': vinfo.get('description'),
                    'l2vni': vinfo.get('l2vni'),
                    'vrf': vinfo.get('vrf'),
                    'ip': vinfo.get('ip'),
                    'vrr_vip': vinfo.get('vrr_vip'),
                    'ip6': vinfo.get('ip6'),
                    'vrr_vip6': vinfo.get('vrr_vip6')
                })
                unique_devices.add(hostname)
                if vinfo.get('vrf'):
                    vrfs.add(vinfo['vrf'])

    for vlan_name in vlan_templates:
        if vlan_name in vlan_device_map:
            vlan_device_map[vlan_name].append(hostname)
        else:
            vlan_device_map[vlan_name] = [hostname]

# {VLAN profile: files of groups that list it}. Without an INI inventory NFA
# cannot tell which devices such a group has
group_files = {}
if _inventory_ini(inventory_base) is None:
    for _group, _vars in _group_vars_by_group(inventory_base).items():
        _list, _file = _vars.get('vlan_templates', (None, ''))
        for vlan_name in _list if _group != 'all' and isinstance(_list, list) else ():
            group_files.setdefault(str(vlan_name), []).append(_file)

# Scan all host_vars files for vlan_templates
# (host_vars may use either extension; .yaml wins when both exist)
for host_file in glob.glob(os.path.join(host_vars_dir, '*.yaml')) + glob.glob(os.path.join(host_vars_dir, '*.yml')):
    hostname = os.path.basename(host_file).rsplit('.', 1)[0]
    if hostname in seen_hosts:
        continue
    seen_hosts.add(hostname)
    
    try:
        host_data = _load_inventory_yaml(host_file)
        _count_vlans(hostname, host_data)
    except Exception as e:
        parse_errors[os.path.basename(host_file)] = str(e)
for hostname, host_data in _other_devices(inventory_base, seen_hosts):
    _count_vlans(hostname, host_data)
for _devices in vlan_device_map.values():
    _devices.sort()

_resp = {
    'success': True,
    'vlan_profiles': vlan_profiles,
    'vlan_profiles_revision': vlan_profiles_revision,
    'elsewhere': _kept_elsewhere(vlan_file, 'vlan_profiles'),
    'vlan_device_map': vlan_device_map,
    'group_files': group_files,
    'host_vlans': sorted(host_vlans, key=lambda v: (int(v['vlan_id']) if v['vlan_id'].isdigit() else 0, v['device'], v['group'])),
    'device_count': len(unique_devices),
    'vrf_count': len(vrfs)
}
if parse_errors:
    _resp['parse_errors'] = parse_errors
    _resp['warning'] = 'Some host_vars files could not be parsed: ' + ', '.join(parse_errors)
print(json.dumps(_resp, default=str))
PYTHON
}

# Fabric-wide port/profile inventory in one pass. Feeds the migration page's
# "Current State" panel, which needs every profiled port at once instead of the
# per-device get-device round trips the wizard makes.
get_fabric_port_state() {
    python3 << 'PYTHON'
import json
import yaml  # PyYAML - faster for read-only operations
import os
import glob

class _HostLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    pass
# A value that ansible-vault encrypted (!vault) is no reason to leave out the device
_HostLoader.add_multi_constructor('!', lambda _loader, _tag, _node: _node.value if isinstance(_node, yaml.ScalarNode) else None)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
inventory_base = os.path.join(ansible_dir, 'inventory')
host_vars_dir = os.path.join(inventory_base, 'host_vars')
port_profiles_file = os.path.join(inventory_base, 'group_vars', 'all', 'sw_port_profiles.yaml')
vlan_profiles_file = os.path.join(inventory_base, 'group_vars', 'all', 'vlan_profiles.yaml')

port_profiles = {}
if os.path.exists(port_profiles_file):
    try:
        with open(port_profiles_file, 'r') as f:
            port_profiles = (yaml.load(f, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)) or {}).get('sw_port_profiles', {}) or {}
    except Exception:
        port_profiles = {}

# Same shape get_device() returns, so the page resolves profile -> vlan -> vrf
# with its existing profileInfo() helper.
vlan_profiles_data = {}
if os.path.exists(vlan_profiles_file):
    try:
        with open(vlan_profiles_file, 'r') as f:
            vp_config = yaml.load(f, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)) or {}
        for profile_name, profile_data in (vp_config.get('vlan_profiles', {}) or {}).items():
            if not profile_data or 'vlans' not in profile_data:
                continue
            vlans = profile_data['vlans'] or {}
            try:
                vlan_ids = sorted(int(v) for v in vlans.keys())
            except (TypeError, ValueError):
                vlan_ids = []
            first_id = vlan_ids[0] if vlan_ids else None
            first_cfg = vlans.get(str(first_id)) or vlans.get(first_id) or {}
            vlan_profiles_data[profile_name] = {
                'description': first_cfg.get('description', ''),
                'vrf': first_cfg.get('vrf', 'default'),
                'vlans': vlans,
            }
    except Exception:
        vlan_profiles_data = {}

ports = []
devices = set()
parse_errors = {}
# (host_vars may use either extension; .yaml wins when both exist,
# because "foo.yaml" sorts before "foo.yml")
seen_hosts = set()

for host_file in sorted(glob.glob(os.path.join(host_vars_dir, '*.yaml')) +
                        glob.glob(os.path.join(host_vars_dir, '*.yml'))):
    hostname = os.path.basename(host_file).rsplit('.', 1)[0]
    if hostname in seen_hosts:
        continue
    seen_hosts.add(hostname)
    try:
        with open(host_file, 'r') as f:
            host_data = yaml.load(f, Loader=_HostLoader) or {}
    except Exception as e:
        parse_errors[os.path.basename(host_file)] = str(e)
        continue

    for section in ('interfaces', 'bonds'):
        node = host_data.get(section) or {}
        if not isinstance(node, dict):
            continue
        for name, cfg in node.items():
            if not isinstance(cfg, dict):
                continue
            profile = cfg.get('sw_port_profile')
            # A profile is what makes a port migration material; L3 ports, bond
            # members and breakout parents never carry one.
            if not isinstance(profile, str) or not profile:
                continue
            devices.add(hostname)
            ports.append([hostname, str(name), str(cfg.get('description') or ''), profile])

_resp = {
    'success': True,
    'ports': ports,
    'port_profiles': port_profiles,
    'vlan_profiles': vlan_profiles_data,
    'device_count': len(devices),
}
if parse_errors:
    _resp['parse_errors'] = parse_errors
    _resp['warning'] = 'Some host_vars files could not be parsed: ' + ', '.join(parse_errors)
print(json.dumps(_resp, default=str))
PYTHON
}

# The answer of a list whose file is not there: this project has only just begun,
# and the first profile writes the file, or it keeps them in another one
answer_without_file() {
    POST_DATA="$1" python3 << PYTHON
$NFA_REF_SCAN_DEF
import json
import os
_key, _answer = json.loads(os.environ['POST_DATA'])
_answer['elsewhere'] = _kept_elsewhere(os.path.join(os.environ['ANSIBLE_DIR'], 'inventory', 'group_vars', 'all', _key + '.yaml'), _key)
print(json.dumps(_answer))
PYTHON
}

# Get port profiles
get_port_profiles() {
    local port_file="$ANSIBLE_DIR/inventory/group_vars/all/sw_port_profiles.yaml"
    
    if [[ ! -e "$port_file" ]]; then
        answer_without_file '["sw_port_profiles", {"success": true, "port_profiles": {}, "port_profiles_revision": ""}]'
        return
    fi
    
    python3 << 'PYTHON'
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
import tempfile
import shutil
import os
import sys

sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import filled
except ModuleNotFoundError:
    from nfa.fabric_inventory import filled

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
port_file = f"{ansible_dir}/inventory/group_vars/all/sw_port_profiles.yaml"

try:
    # The revision is the sha256 of the bytes that are parsed; the Edit Port
    # Profile form posts it back as expected_revision
    import hashlib
    import io
    with open(port_file, 'rb') as f:
        port_raw = f.read()
    # A stream that carries the file name, so that a YAML error names the
    # file, not "<byte string>"
    port_stream = io.BytesIO(port_raw)
    port_stream.name = port_file
    config = filled(yaml.load(port_stream) or {})

    # The flags are handed out as the role reads them. Ansible (YAML 1.1)
    # takes a plain yes / no / on / off for a boolean, and this loader
    # returns it as text. A quoted word is text for Ansible as well (and
    # true for the role, like any text): with preserve_quotes it is a
    # subclass of str here and stays what it is.
    _words = {'yes': True, 'Yes': True, 'YES': True, 'on': True, 'On': True, 'ON': True,
              'no': False, 'No': False, 'NO': False, 'off': False, 'Off': False, 'OFF': False}
    _profiles = config.get('sw_port_profiles') if hasattr(config, 'get') else None
    for _pd in (_profiles.values() if hasattr(_profiles, 'values') else ()):
        for _fk in ('trunk_allowed_vlan_all', 'stp_bpduguard', 'stp_portadminedge', 'stp_portautoedge',
                    'stp_portautoedgedisable', 'stp_portbpdufilter'):
            _fv = _pd.get(_fk) if hasattr(_pd, 'get') else None
            if type(_fv) is str and _fv in _words:
                _pd[_fk] = _words[_fv]

    print(json.dumps({
        'success': True,
        'port_profiles': config.get('sw_port_profiles', {}),
        'port_profiles_revision': hashlib.sha256(port_raw).hexdigest()
    }, default=str))

except Exception as e:
    print(json.dumps({
        'success': False,
        'error': str(e)
    }))
PYTHON
}

# Get BGP Profiles
get_bgp_profiles() {
    local bgp_file="$ANSIBLE_DIR/inventory/group_vars/all/bgp_profiles.yaml"
    
    if [[ ! -e "$bgp_file" ]]; then
        answer_without_file '["bgp_profiles", {"success": true, "profiles": [], "bgp_profiles": {}, "bgp_profiles_revision": "", "infra_vrfs": ["default"]}]'
        return
    fi
    
    python3 << 'PYTHON'
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
import tempfile
import shutil
import os
import sys

sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import filled
except ModuleNotFoundError:
    from nfa.fabric_inventory import filled

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"

try:
    # The revision is the sha256 of the bytes that are parsed; the Edit BGP
    # Profile form posts it back as expected_revision
    import hashlib
    import io
    with open(bgp_file, 'rb') as f:
        bgp_raw = f.read()
    # A stream that carries the file name, so that a YAML error names the
    # file, not "<byte string>"
    bgp_stream = io.BytesIO(bgp_raw)
    bgp_stream.name = bgp_file
    config = filled(yaml.load(bgp_stream) or {})

    bgp_profiles = config.get('bgp_profiles')
    if not hasattr(bgp_profiles, 'items'):
        bgp_profiles = {}    # an expression, which Ansible computes
    # Filtered name list for dropdowns (exclude names containing UNDERLAY;
    # YAML reads a name of digits as a number, which no form can use)
    profiles = [{'name': name} for name in sorted(name for name in bgp_profiles if isinstance(name, str))
                if 'UNDERLAY' not in name.upper()]

    print(json.dumps({
        'success': True,
        'profiles': profiles,
        'bgp_profiles': bgp_profiles,
        'bgp_profiles_revision': hashlib.sha256(bgp_raw).hexdigest(),
        'infra_vrfs': config.get('infra_vrfs') or ['default']
    }, default=str))

except Exception as e:
    print(json.dumps({
        'success': False,
        'error': str(e)
    }))
PYTHON
}

# Create BGP Profile (using ruamel.yaml to preserve comments)
create_bgp_profile() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import os
import re
import sys
import tempfile
import shutil
from ruamel.yaml import YAML

yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

profile_name = data.get('profile_name', '').strip()
redistribute_connected = data.get('redistribute_connected', True)
redistribute_static = data.get('redistribute_static', False)
export_to_evpn_type5 = data.get('export_to_evpn_type5', False)
enable_evpn = data.get('enable_evpn', False)
peer_groups = data.get('peer_groups', {})

if not profile_name:
    print(json.dumps({'success': False, 'error': 'Profile name is required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', profile_name):
    print(json.dumps({'success': False, 'error': 'Invalid profile name (allowed: letters, digits, _ . -)'}))
    sys.exit(0)

# The BGP Profiles table and the VRF profile lists hide every name that
# contains UNDERLAY: a profile created under such a name could not be viewed,
# edited, deleted or selected afterwards
if 'UNDERLAY' in profile_name.upper():
    print(json.dumps({'success': False, 'error': f'Profile name {profile_name} contains UNDERLAY. Profiles with UNDERLAY in the name are hidden on the VRF Report page and in the VRF profile lists. Use another name, or add the profile to bgp_profiles.yaml in Fabric Editor.'}))
    sys.exit(0)

# The role renders peer-group names and neighbors as unquoted keys
_pg_error = _nfa_yaml11_peer_groups_error(peer_groups)
if _pg_error:
    print(json.dumps({'success': False, 'error': _pg_error}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"

try:
    config = {}
    if os.path.exists(bgp_file):
        with open(bgp_file, 'r') as f:
            config = yaml.load(f) or {}
        if config.get('bgp_profiles') is not None and not hasattr(config['bgp_profiles'], 'items'):
            # An expression that puts them together stays
            raise ValueError('bgp_profiles in group_vars/all/bgp_profiles.yaml is an expression or a list, which a new profile would replace. Add the profile there, in Fabric Editor. Nothing was saved')
    else:
        _begin_file(bgp_file, 'bgp_profiles')
    
    if config.get('bgp_profiles') is None:
        config['bgp_profiles'] = {}
    
    if profile_name in config['bgp_profiles']:
        print(json.dumps({'success': False, 'error': f'Profile {profile_name} already exists'}))
        sys.exit(0)
    
    # Build profile entry
    profile_entry = {
        'ipv4_unicast_af': {
            'redistribute_connected_routes': redistribute_connected,
            'redistribute_static_routes': redistribute_static
        }
    }
    
    if export_to_evpn_type5:
        profile_entry['ipv4_unicast_af']['export_to_evpn_type5'] = True
    
    if enable_evpn:
        profile_entry['l2vpn_evpn_af'] = {'enable_evpn': True}
    
    if peer_groups:
        # Existing data omits enable_evpn when off - drop explicit false
        for pg_val in peer_groups.values():
            if hasattr(pg_val, 'get') and pg_val.get('enable_evpn') is False:
                pg_val.pop('enable_evpn', None)
        profile_entry['peer_groups'] = peer_groups

    # In front of the comment lines that introduce what follows the profiles
    _yaml_set(config['bgp_profiles'], profile_name, profile_entry)
    
    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(bgp_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, bgp_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            yaml.dump(config, _tmp_f)
        shutil.move(_tmp_path, bgp_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise
    
    print(json.dumps({
        'success': True,
        'message': f'BGP profile {profile_name} created successfully'
    }))

except Exception as e:
    print(json.dumps({
        'success': False,
        'error': str(e)
    }))
PYTHON
}

# Update BGP Profile (using ruamel.yaml to preserve comments)
update_bgp_profile() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import os
import re
import sys
import glob
import tempfile
import shutil
from ruamel.yaml import YAML

yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)

def _drop_key(_map, _key):
    # _map.pop(_key, None) where only the lines of the key go. ruamel holds
    # the comment lines and blank lines that follow a key on that key, and
    # they introduce what comes after it. They move behind the key in front
    # (_yaml_del) or, with the first key, in front of the key that follows.
    # The lines ruamel holds in front of the key (it does so behind a flow
    # value, and an earlier call here does) stay as well. Nothing is moved
    # behind a block mapping or list that this save has emptied: ruamel
    # writes such a value at column 0 once its key carries a comment, which
    # is not YAML. Best effort, like _yaml_del: a failure leaves the plain pop.
    try:
        _own = _yaml_own_keys(_map)
        _pos = _own.index(_key)
        _lines = list((_map.ca.items.get(_key) or [None, None])[1] or [])
        if _pos > 0:
            _holder, _k, _slot = _yaml_tail_slot(_map, _own[_pos - 1])
            _leaf = _holder[_k]
            if not (hasattr(_leaf, "ca") and not len(_leaf) and _leaf.fa.flow_style() is False):
                if _lines:
                    _yaml_tail_give(_map, _own[_pos - 1], "".join(" " * _t.start_mark.column + _t.value for _t in _lines))
                _yaml_del(_map, _key)
        elif len(_own) > 1:
            _rest = _yaml_tail_take(_map, _key)
            if _rest:
                from ruamel.yaml.error import CommentMark
                from ruamel.yaml.tokens import CommentToken
                _lines.append(CommentToken(_rest, CommentMark(0), None))
            if _lines:
                _toks = _map.ca.items.setdefault(_own[1], [None, None, None, None])
                _toks[1] = _lines + list(_toks[1] or [])
    except Exception:
        pass
    _map.pop(_key, None)

def _rename_key(_map, _old, _new, _value):
    # The entry keeps its place in the file. The comment lines that introduce
    # the one after it are held behind this one, and at the end of the file
    # they would stand under the wrong name.
    _own = _yaml_own_keys(_map)
    _behind = _own[_own.index(_old) + 1:] if _old in _own else []
    del _map[_old]
    _map[_new] = _value
    try:
        for _k in _behind:
            _map.move_to_end(_k)
        # A comment on the line of the name stays on that line
        if _old in _map.ca.items:
            _map.ca.items[_new] = _map.ca.items.pop(_old)
    except Exception:
        pass

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

original_name = data.get('original_name', '').strip()
profile_name = data.get('profile_name', '').strip()
redistribute_connected = data.get('redistribute_connected', True)
redistribute_static = data.get('redistribute_static', False)
export_to_evpn_type5 = data.get('export_to_evpn_type5', False)
enable_evpn = data.get('enable_evpn', False)
peer_groups = data.get('peer_groups', {})
removed_peer_groups = data.get('removed_peer_groups', []) or []
renamed_peer_groups = data.get('renamed_peer_groups') or {}

if not original_name or not profile_name:
    print(json.dumps({'success': False, 'error': 'Profile names are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', profile_name):
    print(json.dumps({'success': False, 'error': 'Invalid profile name (allowed: letters, digits, _ . -)'}))
    sys.exit(0)

# A rename to a name that contains UNDERLAY would hide the profile from the
# BGP Profiles table and the VRF profile lists. A profile that already
# carries such a name is saved under it.
if profile_name != original_name and 'UNDERLAY' in profile_name.upper():
    print(json.dumps({'success': False, 'error': f'Profile name {profile_name} contains UNDERLAY. Profiles with UNDERLAY in the name are hidden on the VRF Report page and in the VRF profile lists. Use another name, or add the profile to bgp_profiles.yaml in Fabric Editor.'}))
    sys.exit(0)

# The reference check and the removal below must read the same names: a JSON
# object here would pass the check as no list and still be iterated
if not isinstance(removed_peer_groups, list):
    print(json.dumps({'success': False, 'error': 'removed_peer_groups must be a list of peer group names'}))
    sys.exit(0)
if (not isinstance(renamed_peer_groups, dict) or len(set(map(str, renamed_peer_groups.values()))) < len(renamed_peer_groups)
        or any(name not in peer_groups for name in renamed_peer_groups.values())):
    print(json.dumps({'success': False, 'error': 'renamed_peer_groups must have a name in peer_groups for each group'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"

try:
    _conflict = _v_revision_conflict(bgp_file, data.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    with open(bgp_file, 'r') as f:
        config = yaml.load(f) or {}

    if 'bgp_profiles' not in config or original_name not in config['bgp_profiles']:
        print(json.dumps({'success': False, 'error': f'Profile {original_name} not found'}))
        sys.exit(0)

    if original_name != profile_name and profile_name in config['bgp_profiles']:
        print(json.dumps({'success': False, 'error': f'Profile {profile_name} already exists'}))
        sys.exit(0)

    # A peer group that leaves the profile (removed, or renamed) must not still
    # be named by a host-level peer. Fabric Exit stores its peers that way, and
    # the role refuses to render a device whose peer names a group its profile
    # does not have.
    _cur_entry = config['bgp_profiles'].get(original_name)
    _cur_pgs = _cur_entry.get('peer_groups') if hasattr(_cur_entry, 'get') else None
    if not hasattr(_cur_pgs, 'get'):
        _cur_pgs = {}
    _renamed = {g: new for g, new in renamed_peer_groups.items() if g != new and g in _cur_pgs}
    _leaving = [g for g in removed_peer_groups
                if (g not in peer_groups or g in _renamed.values()) and g in _cur_pgs] + list(_renamed)
    for _new_name in _renamed.values():
        if _new_name in _cur_pgs and _new_name not in _leaving:
            print(json.dumps({'success': False, 'error': f'BGP profile {original_name} already has a peer group {_new_name}. Nothing was changed.'}))
            sys.exit(0)
    if _leaving:
        _pg_refs = _scan_peer_group_refs(os.path.join(ansible_dir, 'inventory'), yaml, original_name, _leaving)
        if _pg_refs:
            _named = ', '.join(f"{r['device']}/{r['vrf']} {r['peer']}" for r in _pg_refs)
            _groups = ', '.join(sorted(set(r['peer_group'] for r in _pg_refs)))
            print(json.dumps({'success': False, 'references': _pg_refs, 'error': f'Peer group {_groups} of BGP profile {original_name} is still used by host-level peers: {_named}. Removing or renaming it would leave their peer_group pointing at a group that no longer exists, and the configuration of those devices could not be generated. Delete these peers on Fabric Exit, or change the name in host_vars, first. Nothing was changed.'}))
            sys.exit(0)
        _refuse_unwritable(os.path.join(ansible_dir, 'inventory'), [], _ref_summary(sorted(map(str, _leaving)), 3, ', '))
        _broken = next(filter(None, (_broken_file_problem(os.path.join(ansible_dir, 'inventory'), yaml, _g, 'changed') for _g in _leaving)), None)
        if _broken:
            print(json.dumps({'success': False, 'error': 'Peer group ' + _broken}))
            sys.exit(0)

    if original_name != profile_name:
        _base = os.path.join(ansible_dir, 'inventory')
        _refuse_unwritable(_base, [_ref['file'] for _ref in _scan_bgp_profile_refs(_base, yaml, original_name, True)], original_name)

    # MERGE onto the existing entry so route-leaking (ipv4_unicast_af.route_import
    # from_vrf/route_map) and dict-form per-peer attributes are preserved.
    profile_entry = config['bgp_profiles'].get(original_name)
    if not hasattr(profile_entry, 'get'):
        profile_entry = {}

    # The role reads an absent key as off, so an off value is stored only
    # over a key that is already there: a profile without ipv4_unicast_af
    # (IPv6-only) keeps none unless something in it is switched on.
    # A key that is there is rewritten only when the form changes what it
    # means to the role. Ansible loads the file as YAML 1.1, where yes and on
    # are true as well, while this loader (YAML 1.2) returns them as text: a
    # save without changes must not turn such a value into false.
    def _flag_on(_val):
        return _val is True or (isinstance(_val, str) and _val.strip().lower() in ('true', 'yes', 'on'))
    # A peer-group flag as the dialog shows it and as the role reads it: on
    # when the key holds a value, except the words Ansible reads as false
    # (no, off) that this loader returns as text
    def _group_flag_on(_val):
        return bool(_val) and not (isinstance(_val, str) and _val.strip().lower() in ('false', 'no', 'off'))
    af = profile_entry.get('ipv4_unicast_af')
    af_exists = hasattr(af, 'get')
    if not af_exists:
        af = {}
    for _af_key, _af_val in (('redistribute_connected_routes', redistribute_connected),
                             ('redistribute_static_routes', redistribute_static)):
        if _af_key in af:
            if _flag_on(af[_af_key]) != bool(_af_val):
                af[_af_key] = _af_val
        elif _af_val:
            af[_af_key] = _af_val
    # The two EVPN boxes follow the same rule: a box that is saved the way
    # the dialog opened it leaves the key as it is written (a yes, an
    # explicit false, the other keys of l2vpn_evpn_af)
    if _flag_on(af.get('export_to_evpn_type5')) != bool(export_to_evpn_type5):
        if export_to_evpn_type5:
            af['export_to_evpn_type5'] = True
        else:
            _drop_key(af, 'export_to_evpn_type5')
    if not af_exists and af:
        profile_entry['ipv4_unicast_af'] = af
    # NOTE: af['route_import'] intentionally left untouched (route leaking).

    evpn = profile_entry.get('l2vpn_evpn_af')
    if _flag_on(evpn.get('enable_evpn') if hasattr(evpn, 'get') else None) != bool(enable_evpn):
        if enable_evpn:
            if not hasattr(evpn, 'get'):
                evpn = {}
                profile_entry['l2vpn_evpn_af'] = evpn
            evpn['enable_evpn'] = True
        else:
            _drop_key(profile_entry, 'l2vpn_evpn_af')

    # A group that gets another name keeps all that the form does not show: its
    # password, multihop_ttl, policies, and the settings and comments of its
    # peers. By way of a name that no group has, so that two can swap theirs.
    if _renamed:
        for _new_name in _renamed.values():
            if _nfa_yaml11_name_error(_new_name):
                print(json.dumps({'success': False, 'error': _nfa_yaml11_name_error(_new_name)}))
                sys.exit(0)
        if (not set(_renamed) <= set(_yaml_own_keys(_cur_pgs)) or 'peer_groups' not in _yaml_own_keys(_cur_entry)
                or any(hasattr(_node, 'yaml_anchor') and _yaml_anchored(_node) for _node in (_cur_entry, _cur_pgs))):
            print(json.dumps({'success': False, 'error': f'BGP profile {original_name} shares its peer groups with another place of bgp_profiles.yaml through a YAML anchor, so a new name would count there as well. Rename the group in the file itself (Fabric Editor). Nothing was changed.'}))
            sys.exit(0)
        for g in removed_peer_groups:
            if g in _renamed.values():
                _drop_key(_cur_pgs, g)
        for g in _renamed:
            _rename_key(_cur_pgs, g, '\0' + g, _cur_pgs[g])
        for g, _new_name in _renamed.items():
            _rename_key(_cur_pgs, '\0' + g, _new_name, _cur_pgs['\0' + g])
            # Fabric Exit knows a group by that name, any other by the key
            if g == 'External' and hasattr(_cur_pgs[_new_name], 'get') and 'fabric_exit' not in _cur_pgs[_new_name]:
                _yaml_set(_cur_pgs[_new_name], 'fabric_exit', True)

    # Merge peer_groups so existing per-peer dict attributes survive. Only the
    # peer groups the modal sends are touched; others are left intact.
    if peer_groups:
        existing_pg = profile_entry.get('peer_groups')
        # The role renders peer-group names and neighbors as unquoted keys
        _pg_error = _nfa_yaml11_peer_groups_error(peer_groups, existing_pg)
        if _pg_error:
            print(json.dumps({'success': False, 'error': _pg_error}))
            sys.exit(0)
        if not hasattr(existing_pg, 'get'):
            existing_pg = {}
            profile_entry['peer_groups'] = existing_pg
        for pg_name, pg_val in peer_groups.items():
            # Peer-group enable_evpn from the form is the wanted on/off state.
            # An unchanged state leaves the key as it is written (an explicit
            # false, a yes); switching it off removes the key, since existing
            # data omits it when EVPN is disabled.
            cur = existing_pg.get(pg_name)
            if hasattr(pg_val, 'get') and 'enable_evpn' in pg_val:
                _evpn_shown = _group_flag_on(cur.get('enable_evpn')) if hasattr(cur, 'get') else False
                if bool(pg_val.get('enable_evpn')) == _evpn_shown:
                    pg_val.pop('enable_evpn', None)
                elif not pg_val.get('enable_evpn'):
                    pg_val.pop('enable_evpn', None)
                    if hasattr(cur, 'pop'):
                        _drop_key(cur, 'enable_evpn')
            # enable_bfd from the form is the wanted on/off state of an
            # existing group. BFD is on when bfd.profile is set (the role
            # prefers it) or enable_bfd is true; an unchanged state leaves the
            # keys of the group as they are.
            if hasattr(cur, 'get') and hasattr(pg_val, 'get') and 'enable_bfd' in pg_val:
                _bfd = cur.get('bfd')
                _bfd_profile = _bfd.get('profile') if hasattr(_bfd, 'get') else None
                _have_bfd = _bfd_profile is not None or _group_flag_on(cur.get('enable_bfd'))
                if bool(pg_val.get('enable_bfd')) == _have_bfd:
                    pg_val.pop('enable_bfd', None)
                elif _bfd_profile is not None:
                    print(json.dumps({'success': False, 'error': f'Peer group {pg_name} gets BFD from bfd.profile "{_bfd_profile}", which this form cannot switch off. Remove the bfd block of the peer group in bgp_profiles.yaml to disable BFD.'}))
                    sys.exit(0)
            # The role renders peer_type as remote-as, so the file can hold a
            # remote AS number as well, which it has as an integer and the
            # form posts as text. The key is written only when the form
            # changes it; an empty value adds none, and a number that is new
            # to a group (a renamed group) is stored as a number.
            if hasattr(pg_val, 'get') and 'peer_type' in pg_val:
                _pt = pg_val.get('peer_type')
                _pt = '' if _pt is None else str(_pt).strip()
                _cur_pt = cur.get('peer_type') if hasattr(cur, 'get') else None
                if not _pt or (_cur_pt is not None and str(_cur_pt).strip() == _pt):
                    pg_val.pop('peer_type', None)
                elif _pt.isascii() and _pt.isdigit() and not _pt.startswith('0'):
                    pg_val['peer_type'] = int(_pt)
            if hasattr(cur, 'update') and hasattr(pg_val, 'items'):
                # An emptied Description box arrives as an empty string and
                # removes the key; the role reads an absent key as none.
                if 'description' in pg_val and not str(pg_val.get('description') or '').strip():
                    pg_val.pop('description', None)
                    _drop_key(cur, 'description')
                # The box shows the stored description as trimmed text. The
                # same text coming back leaves the key as the file has it: a
                # number stays a number, and a plain yes, which Ansible reads
                # as true, is not quoted into text.
                elif ('description' in pg_val and cur.get('description') is not None
                        and str(cur.get('description')).strip() == str(pg_val.get('description')).strip()):
                    pg_val.pop('description', None)
                # Merge peers per-key: the modal sends the authoritative peer
                # set (values are {}), so keep existing attrs (weight, policy,
                # soft_reconfiguration) for retained peers and drop absent ones.
                new_peers = pg_val.pop('peers', None)
                cur.update(pg_val)
                if new_peers is not None:
                    old_peers = cur.get('peers')
                    if not new_peers:
                        # An emptied Peers box removes every peer and keeps the
                        # peers key, empty: the role hands the auto-discovered
                        # and the host_vars neighbors to the first group
                        # WITHOUT that key. A group that names no peer is left
                        # as it is.
                        if old_peers:
                            # The lines that follow the peers introduce what
                            # comes after the group and stay behind the key.
                            # Peers that come through a merge key are not
                            # searched: their lines follow another group.
                            _rest = ''
                            try:
                                if 'peers' in _yaml_own_keys(cur):
                                    _rest = _yaml_tail_take(cur, 'peers')
                            except Exception:
                                pass
                            cur['peers'] = [] if isinstance(old_peers, list) else {}
                            # The comments of the peers go with them. One above
                            # the first peer is held on this key, and ruamel
                            # would write it between the key and the empty
                            # value, which is not YAML.
                            if hasattr(cur, 'ca'):
                                cur.ca.items.pop('peers', None)
                            try:
                                _yaml_tail_give(cur, 'peers', _rest)
                            except Exception:
                                pass
                    elif not isinstance(new_peers, (dict, list)):
                        cur['peers'] = new_peers
                    else:
                        # The request names the peers and the file keeps its
                        # shape. The form shows the names only and posts them
                        # by their look, whatever the file holds: a list when
                        # no line is an address, a mapping of empty values
                        # when one is. The role reads the settings of a peer
                        # (weight, policy, password) from a mapping only, so
                        # the stored peers are edited in place: a peer that
                        # stays keeps its key, plain or quoted (an all-decimal
                        # IPv6 neighbor is written back as it was, also when
                        # the profile is renamed), its settings and its
                        # comments, only a peer the request adds is a new
                        # key, and the lines after the peers stay there.
                        _want = new_peers if hasattr(new_peers, 'items') else dict.fromkeys(new_peers)
                        if hasattr(old_peers, 'items') and old_peers:
                            _add = [p for p in _want if p not in old_peers]
                            _put = [p for p in _want if p in old_peers and _want[p]]
                            _drop = [_k for _k in old_peers if _k not in _want]
                            if (_add or _put or _drop) and ('peers' not in _yaml_own_keys(cur)
                                    or (hasattr(old_peers, 'yaml_anchor') and _yaml_anchored(old_peers))):
                                # Shared through an alias or a merge key with
                                # groups that keep the peers they have: this
                                # group gets a mapping of its own
                                old_peers = dict(old_peers)
                                cur['peers'] = old_peers
                            # The copy still holds the values of the shared
                            # peers, and the lines that follow those peers
                            # are kept on the last of them, in the group they
                            # are shared with. _yaml_set and _yaml_del would
                            # take them from there, so only the stored
                            # mapping (.ca) is edited through them.
                            _stored = hasattr(old_peers, 'ca')
                            for p in _add:
                                if _stored:
                                    _yaml_set(old_peers, p, _want[p] or {})
                                else:
                                    old_peers[p] = _want[p] or {}
                            for p in _put:
                                old_peers[p] = _want[p]
                            for p in _drop:
                                if _stored:
                                    _yaml_del(old_peers, p)
                                else:
                                    del old_peers[p]
                        elif isinstance(old_peers, list) and old_peers and not any(_want.values()):
                            # Names only: a list stays a list, and the same
                            # names in the same order are not written
                            _names = [str(p) for p in new_peers]
                            if _names != [str(_i) for _i in old_peers]:
                                _stored_items = {str(_i): _i for _i in old_peers}
                                _yaml_set(cur, 'peers', [_stored_items.get(p, p) for p in _names])
                        else:
                            # No peer is stored, or the request carries
                            # settings, which a list cannot hold: the request
                            # decides the shape
                            _yaml_set(cur, 'peers', new_peers)
            else:
                existing_pg[pg_name] = pg_val

    # Delete peer groups the modal explicitly removed
    if removed_peer_groups:
        existing_pg = profile_entry.get('peer_groups')
        if hasattr(existing_pg, 'pop'):
            _gone = [g for g in removed_peer_groups if g not in peer_groups and g in existing_pg]
            # The last group is gone: drop the key. The role reads an absent
            # peer_groups like an empty one, and ruamel writes an emptied block
            # mapping that carried a comment as "{}" at column 0 (not YAML).
            # The same would happen to the profile itself when this was its
            # only key, so there the key stays, with a plain empty mapping.
            # The lines that follow a removed group, or the dropped key,
            # stay in the file (_drop_key).
            if _gone and len(set(_gone)) == len(existing_pg) and len(profile_entry) > 1:
                _drop_key(profile_entry, 'peer_groups')
            elif _gone and len(set(_gone)) == len(existing_pg):
                # The only key of the profile: _yaml_keep writes the empty
                # mapping next to it, with the comment lines that stood above
                # the first group behind it. ruamel 0.17 writes the emptied
                # block itself at column 0.
                _yaml_keep(profile_entry, 'peer_groups', [])
            else:
                for pg_name in _gone:
                    _drop_key(existing_pg, pg_name)
                if not existing_pg:
                    if len(profile_entry) > 1:
                        profile_entry.pop('peer_groups', None)
                    else:
                        profile_entry['peer_groups'] = {}

    if original_name != profile_name:
        _rename_key(config['bgp_profiles'], original_name, profile_name, profile_entry)
    else:
        config['bgp_profiles'][profile_name] = profile_entry

    # The file is replaced only by text that reads back as YAML: Ansible loads
    # it for every host, so one unreadable line stops generate and deploy.
    # The check uses a round-trip loader, like the load above, which also
    # takes the tags Ansible adds (!vault).
    import io
    _out = io.StringIO()
    try:
        yaml.dump(config, _out)
    except _nfa_yaml11().UnreadableYaml as _yexc:
        # The read-back of the dump itself, by the parser Ansible reads with
        print(json.dumps({'success': False, 'error': f'BGP profile {original_name} was not saved: the result would not be valid YAML (line {_yexc.line or "?"}). bgp_profiles.yaml is unchanged; make this change in the file itself (Fabric Editor).'}))
        sys.exit(0)
    try:
        YAML().load(_out.getvalue())
    except Exception as _yexc:
        print(json.dumps({'success': False, 'error': f'BGP profile {original_name} was not saved: the result would not be valid YAML (line {_yexc.problem_mark.line + 1 if getattr(_yexc, "problem_mark", None) else "?"}). bgp_profiles.yaml is unchanged; make this change in the file itself (Fabric Editor).'}))
        sys.exit(0)

    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(bgp_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, bgp_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            _tmp_f.write(_out.getvalue())
        shutil.move(_tmp_path, bgp_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise

    # On rename, rewrite vrfs.*.bgp.bgp_profile references in host_vars (and
    # group_vars, which can also carry vrfs) so no dangling refs are left.
    updated_hosts = []
    update_errors = {}
    inventory_base = os.path.join(ansible_dir, 'inventory')
    _note = _not_written_note(inventory_base, {}, _ref_summary(sorted(map(str, _leaving)), 3, ', ')) if _leaving else ''
    if original_name != profile_name:
        host_vars_dir = os.path.join(inventory_base, 'host_vars')
        ref_files = _iter_inventory_var_files(inventory_base, _exclude=(bgp_file,))
        for hv in ref_files:
            try:
                hv_cfg = _load_if_named(yaml, hv, original_name)
            except OSError:
                continue    # _not_written_note names it
            except Exception as _we:
                update_errors[os.path.relpath(hv, inventory_base)] = _why_not_read(_we)
                continue
            if not hasattr(hv_cfg, 'get'):
                continue
            changed = False
            vrfs = hv_cfg.get('vrfs')
            if hasattr(vrfs, 'items'):
                for _vrf_name, vrf_cfg in vrfs.items():
                    if hasattr(vrf_cfg, 'get'):
                        bgp = vrf_cfg.get('bgp')
                        if hasattr(bgp, 'get') and bgp.get('bgp_profile') == original_name:
                            bgp['bgp_profile'] = profile_name
                            changed = True
            if changed:
                _hpath = ''
                try:
                    _hfd, _hpath = tempfile.mkstemp(dir=os.path.dirname(hv), suffix='.tmp')
                    _nfa_mode_floor(_hfd, hv)
                    with os.fdopen(_hfd, 'w') as _hf:
                        yaml.dump(hv_cfg, _hf)
                    shutil.move(_hpath, hv)
                    if os.path.dirname(hv) == host_vars_dir:
                        updated_hosts.append(os.path.basename(hv).rsplit('.', 1)[0])
                    else:
                        updated_hosts.append(os.path.relpath(hv, inventory_base))
                except Exception as _we:
                    if os.path.exists(_hpath): os.unlink(_hpath)
                    update_errors[os.path.relpath(hv, inventory_base)] = str(_we)
        _note = _not_written_note(inventory_base, update_errors, original_name)

    _resp = {
        'success': True,
        'message': f'BGP profile {profile_name} updated successfully',
        'updated_hosts': updated_hosts
    }
    if update_errors:
        _resp['update_errors'] = update_errors
    if _note:
        _resp['warning'] = _note
    print(json.dumps(_resp))

except Exception as e:
    print(json.dumps({
        'success': False,
        'error': str(e)
    }))
PYTHON
}

# Delete BGP Profile (using ruamel.yaml to preserve comments)
delete_bgp_profile() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import os
import sys
import glob
import tempfile
import shutil
from ruamel.yaml import YAML

yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)

def _drop_key(_map, _key):
    # _map.pop(_key, None) where only the lines of the key go. ruamel holds
    # the comment lines and blank lines that follow a key on that key, and
    # they introduce what comes after it. They move behind the key in front
    # (_yaml_del) or, with the first key, in front of the key that follows.
    # The lines ruamel holds in front of the key (it does so behind a flow
    # value, and an earlier call here does) stay as well. Nothing is moved
    # behind a block mapping or list that this save has emptied: ruamel
    # writes such a value at column 0 once its key carries a comment, which
    # is not YAML. Best effort, like _yaml_del: a failure leaves the plain pop.
    try:
        _own = _yaml_own_keys(_map)
        _pos = _own.index(_key)
        _lines = list((_map.ca.items.get(_key) or [None, None])[1] or [])
        if _pos > 0:
            _holder, _k, _slot = _yaml_tail_slot(_map, _own[_pos - 1])
            _leaf = _holder[_k]
            if not (hasattr(_leaf, "ca") and not len(_leaf) and _leaf.fa.flow_style() is False):
                if _lines:
                    _yaml_tail_give(_map, _own[_pos - 1], "".join(" " * _t.start_mark.column + _t.value for _t in _lines))
                _yaml_del(_map, _key)
        elif len(_own) > 1:
            _rest = _yaml_tail_take(_map, _key)
            if _rest:
                from ruamel.yaml.error import CommentMark
                from ruamel.yaml.tokens import CommentToken
                _lines.append(CommentToken(_rest, CommentMark(0), None))
            if _lines:
                _toks = _map.ca.items.setdefault(_own[1], [None, None, None, None])
                _toks[1] = _lines + list(_toks[1] or [])
    except Exception:
        pass
    _map.pop(_key, None)

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

profile_name = data.get('profile_name', '').strip()

if not profile_name:
    print(json.dumps({'success': False, 'error': 'Profile name is required'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"

try:
    with open(bgp_file, 'r') as f:
        config = yaml.load(f) or {}

    if 'bgp_profiles' not in config or profile_name not in config['bgp_profiles']:
        print(json.dumps({'success': False, 'error': f'Profile {profile_name} not found'}))
        sys.exit(0)

    # Refuse to delete a profile that is still referenced by any VRF's
    # bgp.bgp_profile in host_vars or group_vars (group_vars can also carry
    # vrfs; a dangling ref silently drops the VRF's BGP stanza on render).
    in_use = _scan_bgp_profile_refs(f"{ansible_dir}/inventory", yaml, profile_name)
    if in_use:
        print(json.dumps({
            'success': False,
            'error': f'BGP profile {profile_name} is still in use by {len(in_use)} VRF(s)',
            'in_use': in_use
        }))
        sys.exit(0)
    _refuse_unwritable(f"{ansible_dir}/inventory", [], profile_name)
    _broken = _broken_file_problem(f"{ansible_dir}/inventory", yaml, profile_name)
    if _broken:
        print(json.dumps({'success': False, 'error': 'BGP profile ' + _broken}))
        sys.exit(0)

    # Only the lines of the profile go: the comment lines behind it introduce
    # the profile that follows
    _drop_key(config['bgp_profiles'], profile_name)
    # The last profile is gone: the key stays, with a plain empty mapping.
    # ruamel writes an emptied block mapping whose key still carries a
    # comment (a line above the first profile, one after the key) as "{}" at
    # column 0, which no YAML reader takes.
    if not config['bgp_profiles']:
        _plain_empty(config, 'bgp_profiles')

    # The file is replaced only by text that reads back as YAML: Ansible loads
    # it for every host, so one unreadable line stops generate and deploy
    import io
    _out = io.StringIO()
    try:
        yaml.dump(config, _out)
    except _nfa_yaml11().UnreadableYaml as _yexc:
        # The read-back of the dump itself, by the parser Ansible reads with
        print(json.dumps({'success': False, 'error': f'BGP profile {profile_name} was not deleted: the result would not be valid YAML (line {_yexc.line or "?"}). bgp_profiles.yaml is unchanged; remove the profile in the file itself (Fabric Editor).'}))
        sys.exit(0)
    try:
        YAML().load(_out.getvalue())
    except Exception as _yexc:
        print(json.dumps({'success': False, 'error': f'BGP profile {profile_name} was not deleted: the result would not be valid YAML (line {_yexc.problem_mark.line + 1 if getattr(_yexc, "problem_mark", None) else "?"}). bgp_profiles.yaml is unchanged; remove the profile in the file itself (Fabric Editor).'}))
        sys.exit(0)

    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(bgp_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, bgp_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            _tmp_f.write(_out.getvalue())
        shutil.move(_tmp_path, bgp_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise
    
    _note = _not_written_note(f"{ansible_dir}/inventory", {}, profile_name)
    print(json.dumps(dict({
        'success': True,
        'message': f'BGP profile {profile_name} deleted successfully'
    }, **({'warning': _note} if _note else {}))))

except Exception as e:
    print(json.dumps({
        'success': False,
        'error': str(e)
    }))
PYTHON
}

# Create Port Profile
create_port_profile() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

profile_name = data.get('profile_name', '').strip()
sw_port_mode = data.get('sw_port_mode', 'access')
description = data.get('description', '')
access_vlan = data.get('access_vlan')
native_vlan = data.get('native_vlan')
trunk_allowed_vlans = data.get('trunk_allowed_vlans', [])
trunk_allowed_vlan_all = data.get('trunk_allowed_vlan_all', False)
stp_bpduguard = data.get('stp_bpduguard', True)
stp_portadminedge = data.get('stp_portadminedge', True)
stp_portautoedgedisable = data.get('stp_portautoedgedisable', True)

if not profile_name:
    print(json.dumps({'success': False, 'error': 'Profile name is required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', profile_name):
    print(json.dumps({'success': False, 'error': 'Invalid profile name (allowed: letters, digits, _ . -)'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
port_file = f"{ansible_dir}/inventory/group_vars/all/sw_port_profiles.yaml"

# Load existing
config = {}
if os.path.exists(port_file):
    with open(port_file, 'r') as f:
        config = yaml.load(f) or {}

if 'sw_port_profiles' not in config:
    config['sw_port_profiles'] = {}

if profile_name in config['sw_port_profiles']:
    print(json.dumps({'success': False, 'error': f'Profile {profile_name} already exists'}))
    sys.exit(0)

# Build profile entry
profile_entry = {
    'sw_port_mode': sw_port_mode
}

if description:
    profile_entry['description'] = description

if sw_port_mode == 'access':
    if access_vlan:
        access_vlan = _v_int_range(access_vlan, 1, 4094)
        if access_vlan is None:
            print(json.dumps({'success': False, 'error': 'Invalid access VLAN (must be 1-4094)'}))
            sys.exit(0)
        profile_entry['access_vlan'] = access_vlan
    profile_entry['stp_bpduguard'] = stp_bpduguard
    profile_entry['stp_portadminedge'] = stp_portadminedge
    profile_entry['stp_portautoedgedisable'] = stp_portautoedgedisable
elif sw_port_mode == 'trunk':
    if native_vlan:
        native_vlan = _v_int_range(native_vlan, 1, 4094)
        if native_vlan is None:
            print(json.dumps({'success': False, 'error': 'Invalid native VLAN (must be 1-4094)'}))
            sys.exit(0)
        profile_entry['trunk_untagged'] = native_vlan
    if trunk_allowed_vlan_all:
        profile_entry['trunk_allowed_vlan_all'] = True
    elif trunk_allowed_vlans:
        profile_entry['trunk_allowed_vlan_list'] = trunk_allowed_vlans

_yaml_set(config['sw_port_profiles'], profile_name, profile_entry)

if not os.path.exists(port_file):
    try:
        _begin_file(port_file, 'sw_port_profiles')
    except ValueError as e:
        print(json.dumps({'success': False, 'error': str(e)}))
        sys.exit(0)

_tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(port_file), suffix='.tmp')
_nfa_mode_floor(_tmp_fd, port_file)
try:
    with os.fdopen(_tmp_fd, 'w') as _tmp_f:
        yaml.dump(config, _tmp_f)
    shutil.move(_tmp_path, port_file)
except:
    if os.path.exists(_tmp_path): os.unlink(_tmp_path)
    raise

print(json.dumps({'success': True, 'profile_name': profile_name}))
PYTHON
}

# Update Port Profile
update_port_profile() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
import glob
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

original_name = data.get('original_name', '').strip()
profile_name = data.get('profile_name', '').strip()
sw_port_mode = data.get('sw_port_mode', 'access')
description = data.get('description')  # None = not submitted, '' = explicit clear
access_vlan = data.get('access_vlan')
native_vlan = data.get('native_vlan')
trunk_allowed_vlans = data.get('trunk_allowed_vlans', [])
trunk_allowed_vlan_all = data.get('trunk_allowed_vlan_all', False)
# None = not submitted by the modal (it only sends stp_* in access mode)
stp_bpduguard = data.get('stp_bpduguard')
stp_portadminedge = data.get('stp_portadminedge')
stp_portautoedgedisable = data.get('stp_portautoedgedisable')

if not original_name:
    print(json.dumps({'success': False, 'error': 'Original profile name is required'}))
    sys.exit(0)

if not profile_name:
    print(json.dumps({'success': False, 'error': 'Profile name is required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', profile_name):
    print(json.dumps({'success': False, 'error': 'Invalid profile name (allowed: letters, digits, _ . -)'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
port_file = f"{ansible_dir}/inventory/group_vars/all/sw_port_profiles.yaml"

_conflict = _v_revision_conflict(port_file, data.get('expected_revision'))
if _conflict:
    print(json.dumps(_conflict))
    sys.exit(0)

config = {}
if os.path.exists(port_file):
    with open(port_file, 'r') as f:
        config = yaml.load(f) or {}

if 'sw_port_profiles' not in config or original_name not in config['sw_port_profiles']:
    print(json.dumps({'success': False, 'error': f'Profile {original_name} not found'}))
    sys.exit(0)

# Reject rename onto an already-existing profile name
if original_name != profile_name and profile_name in config['sw_port_profiles']:
    print(json.dumps({'success': False, 'error': f'Profile {profile_name} already exists'}))
    sys.exit(0)

if original_name != profile_name:
    _base = f"{ansible_dir}/inventory"
    _refuse_unwritable(_base, [_ref['file'] for _ref in _scan_port_profile_refs(_base, yaml, original_name, _with_file=True)], original_name)

# Merge on top of the existing entry so keys not covered by the modal
# (e.g. stp_* on trunk profiles) survive the edit.
existing_entry = config['sw_port_profiles'].get(original_name)
if not hasattr(existing_entry, 'get'):
    existing_entry = {}
profile_entry = existing_entry
_yaml_set(profile_entry, 'sw_port_mode', sw_port_mode)

def _unset(_key):
    # An empty field takes a key away only when the key holds a value. One
    # that is written without a value shows as empty in the dialog as well:
    # the field that stays empty is no change, and the key stays as it is
    # written
    if profile_entry.get(_key):
        _yaml_del(profile_entry, _key)

# description: absent/None = leave unchanged, '' = explicit clear
if description is not None:
    if description:
        _yaml_set(profile_entry, 'description', description)
    else:
        _unset('description')

if sw_port_mode == 'access':
    if access_vlan:
        access_vlan = _v_int_range(access_vlan, 1, 4094)
        if access_vlan is None:
            print(json.dumps({'success': False, 'error': 'Invalid access VLAN (must be 1-4094)'}))
            sys.exit(0)
        _yaml_set(profile_entry, 'access_vlan', access_vlan)
    else:
        _unset('access_vlan')
    # Only what was submitted is written (the modal sends a box only when the
    # user changed it): an unchanged save adds no stp_* key and keeps the rest.
    if stp_bpduguard is not None:
        _yaml_set(profile_entry, 'stp_bpduguard', stp_bpduguard)
    if stp_portadminedge is not None:
        _yaml_set(profile_entry, 'stp_portadminedge', stp_portadminedge)
    if stp_portautoedgedisable is not None:
        _yaml_set(profile_entry, 'stp_portautoedgedisable', stp_portautoedgedisable)
    # Access profiles carry no trunk keys
    for k in ('trunk_untagged', 'trunk_allowed_vlan_all', 'trunk_allowed_vlan_list', 'trunk_allowed_vlan_range'):
        _unset(k)
elif sw_port_mode == 'trunk':
    # The modal expresses membership as trunk_allowed_vlan_list/_all only.
    # Template precedence is all > range > list (swp_ports.j2), so a
    # pre-existing trunk_allowed_vlan_range would shadow the edit and is
    # dropped - unless the membership sent is the one the profile has. The
    # role renders the range as it is written (one VLAN ID, one range or
    # several separated by commas) and the modal sends them back entry by
    # entry: an unchanged selection keeps the key, and the list it shadows,
    # untouched. Allow All that is on and stays on keeps all three keys.
    def _trunk_entry_key(_entry):
        # An ID or a range as the list would store it, else the text itself
        if isinstance(_entry, bool) or not isinstance(_entry, (int, str)):
            return None
        _text = str(_entry).strip()
        _num = _v_int_range(_text, 1, 4094)
        if _num is not None:
            return str(_num)
        _span = re.fullmatch(r'([0-9]+)-([0-9]+)', _text)
        return f'{int(_span.group(1))}-{int(_span.group(2))}' if _span else _text
    # Allow All as the role reads it: on when the key holds a value, except
    # the plain words Ansible (YAML 1.1) reads as false, which this loader
    # returns as text. A quoted word is text for Ansible as well, and on:
    # with preserve_quotes it is a subclass of str here.
    _stored_all = profile_entry.get('trunk_allowed_vlan_all')
    _all_off = not _stored_all or (type(_stored_all) is str and _stored_all in ('no', 'No', 'NO', 'off', 'Off', 'OFF'))
    _all_kept = bool(trunk_allowed_vlan_all) and not _all_off
    _range_kept = False
    _stored_range = profile_entry.get('trunk_allowed_vlan_range')
    if (_stored_range and not isinstance(_stored_range, (bool, list, dict))
            and not trunk_allowed_vlan_all and isinstance(trunk_allowed_vlans, list)):
        _range_keys = {_trunk_entry_key(_t) for _t in str(_stored_range).split(',') if _t.strip()}
        _range_kept = bool(_range_keys) and {_trunk_entry_key(_e) for _e in trunk_allowed_vlans} == _range_keys
    if not _range_kept and not _all_kept:
        _unset('trunk_allowed_vlan_range')
    if native_vlan:
        native_vlan = _v_int_range(native_vlan, 1, 4094)
        if native_vlan is None:
            print(json.dumps({'success': False, 'error': 'Invalid native VLAN (must be 1-4094)'}))
            sys.exit(0)
        _yaml_set(profile_entry, 'trunk_untagged', native_vlan)
    else:
        _unset('trunk_untagged')
    # Otherwise the modal payload is authoritative for trunk membership: only
    # the one key submitted remains (neither = no tagged VLANs), so an explicit
    # empty selection cannot leave a stale key behind.
    # Entries are VLAN IDs or ranges such as 100-199 (the role accepts both in
    # trunk_allowed_vlan_list); anything else is refused before the write.
    _allowed = []
    if not trunk_allowed_vlan_all and not _range_kept:
        if not isinstance(trunk_allowed_vlans, list):
            print(json.dumps({'success': False, 'error': 'Allowed VLANs must be a list'}))
            sys.exit(0)
        for _entry in trunk_allowed_vlans:
            _vid = _v_int_range(_entry, 1, 4094)
            # ASCII digits only: the pattern class for digits also matches the
            # digits of other scripts, and the role renders the text as it is
            _rng = re.fullmatch(r'([0-9]+)-([0-9]+)', _entry.strip()) if isinstance(_entry, str) else None
            if _vid is not None:
                pass
            elif _rng and 1 <= int(_rng.group(1)) < int(_rng.group(2)) <= 4094:
                # Stored as lo-hi without leading zeros
                _vid = f'{int(_rng.group(1))}-{int(_rng.group(2))}'
            else:
                print(json.dumps({'success': False, 'error': f'Invalid allowed VLAN {_entry!r} (must be 1-4094 or a range like 100-199)'}))
                sys.exit(0)
            # Each entry once: the role renders one bridge VLAN key per
            # entry, and the form posts an id once per VLAN profile that
            # defines it
            if _vid not in _allowed:
                _allowed.append(_vid)
    _old_allowed = profile_entry.get('trunk_allowed_vlan_list')
    # The key is rewritten only when this save changes what it says to the
    # role: a stored value that already reads as off stays as it is written
    if bool(trunk_allowed_vlan_all) == _all_off and 'trunk_allowed_vlan_all' in profile_entry:
        _yaml_del(profile_entry, 'trunk_allowed_vlan_all')
    if _range_kept or _all_kept:
        pass
    elif trunk_allowed_vlan_all:
        _unset('trunk_allowed_vlan_list')
        _yaml_set(profile_entry, 'trunk_allowed_vlan_all', True)
    elif not _allowed:
        _unset('trunk_allowed_vlan_list')
    elif not (isinstance(_old_allowed, list) and list(_old_allowed) == _allowed):
        # An unchanged list keeps its node, and with it the way it is written
        _yaml_set(profile_entry, 'trunk_allowed_vlan_list', _allowed)
    # Trunk profiles legitimately carry stp_* options, but the modal does not
    # send them in trunk mode: only set what was submitted, preserve the rest.
    if stp_bpduguard is not None:
        _yaml_set(profile_entry, 'stp_bpduguard', stp_bpduguard)
    if stp_portadminedge is not None:
        _yaml_set(profile_entry, 'stp_portadminedge', stp_portadminedge)
    if stp_portautoedgedisable is not None:
        _yaml_set(profile_entry, 'stp_portautoedgedisable', stp_portautoedgedisable)
    # Access-only key does not belong on a trunk profile
    _unset('access_vlan')

# A renamed profile keeps its place in the file: the comment lines that
# follow it introduce the profile after it, and the comment that ends its
# key line stays on that line
if original_name != profile_name:
    _profiles = config['sw_port_profiles']
    try:
        _pos = _yaml_own_keys(_profiles).index(original_name)
        _key_note = _profiles.ca.items.pop(original_name, None)
        del _profiles[original_name]
        _profiles.insert(_pos, profile_name, profile_entry)
        if _key_note is not None:
            _profiles.ca.items[profile_name] = _key_note
    except Exception:
        _profiles.pop(original_name, None)
        _profiles[profile_name] = profile_entry
else:
    config['sw_port_profiles'][profile_name] = profile_entry

_tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(port_file), suffix='.tmp')
_nfa_mode_floor(_tmp_fd, port_file)
try:
    with os.fdopen(_tmp_fd, 'w') as _tmp_f:
        yaml.dump(config, _tmp_f)
    shutil.move(_tmp_path, port_file)
except:
    if os.path.exists(_tmp_path): os.unlink(_tmp_path)
    raise

# On rename, rewrite sw_port_profile references in interfaces{}/bonds{} across
# every inventory var file (host_vars *.yaml/*.yml + group_vars)
updated_hosts = []
update_errors = {}
_note = ''
if original_name != profile_name:
    inventory_base = f"{ansible_dir}/inventory"
    host_vars_dir = os.path.join(inventory_base, 'host_vars')
    for hv in _iter_inventory_var_files(inventory_base, _exclude=(port_file,)):
        try:
            hv_cfg = _load_if_named(yaml, hv, original_name)
        except OSError:
            continue    # _not_written_note names it
        except Exception as _we:
            update_errors[os.path.relpath(hv, inventory_base)] = _why_not_read(_we)
            continue
        if not hasattr(hv_cfg, 'get'):
            continue
        changed = False
        for section in ('interfaces', 'bonds'):
            sect = hv_cfg.get(section)
            if not hasattr(sect, 'items'):
                continue
            for _pname, pcfg in sect.items():
                if hasattr(pcfg, 'get') and pcfg.get('sw_port_profile') == original_name:
                    pcfg['sw_port_profile'] = profile_name
                    changed = True
        if changed:
            _hpath = ''
            try:
                _hfd, _hpath = tempfile.mkstemp(dir=os.path.dirname(hv), suffix='.tmp')
                _nfa_mode_floor(_hfd, hv)
                with os.fdopen(_hfd, 'w') as _hf:
                    yaml.dump(hv_cfg, _hf)
                shutil.move(_hpath, hv)
                if os.path.dirname(hv) == host_vars_dir:
                    updated_hosts.append(os.path.basename(hv).rsplit('.', 1)[0])
                else:
                    updated_hosts.append(os.path.relpath(hv, inventory_base))
            except Exception as _we:
                if os.path.exists(_hpath): os.unlink(_hpath)
                update_errors[os.path.relpath(hv, inventory_base)] = str(_we)
    _note = _not_written_note(inventory_base, update_errors, original_name)

# The devices this change reaches, whichever page it is made on. A group file
# can have ports too: it reaches those of its group
_refs = _scan_port_profile_refs(f"{ansible_dir}/inventory", yaml, profile_name, _with_file=True)
_reached = sorted(set(_ref['device'] for _ref in _refs if _ref['file'].startswith('host_vars')))
_group_files = sorted(set(_ref['file'] for _ref in _refs if not _ref['file'].startswith('host_vars')))
_resp = {'success': True, 'profile_name': profile_name, 'updated_hosts': updated_hosts, 'devices': _reached}
if _group_files:
    _resp['group_files'] = _group_files
if update_errors:
    _resp['update_errors'] = update_errors
if _note:
    _resp['warning'] = _note
print(json.dumps(_resp))
PYTHON
}

# Delete Port Profile
delete_port_profile() {
    acquire_lock
    read_post_body
    export POST_DATA
    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

profile_name = data.get('profile_name', '').strip()

if not profile_name:
    print(json.dumps({'success': False, 'error': 'Profile name is required'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
port_file = f"{ansible_dir}/inventory/group_vars/all/sw_port_profiles.yaml"

config = {}
if os.path.exists(port_file):
    with open(port_file, 'r') as f:
        config = yaml.load(f) or {}

if 'sw_port_profiles' not in config or profile_name not in config['sw_port_profiles']:
    print(json.dumps({'success': False, 'error': f'Profile {profile_name} not found'}))
    sys.exit(0)

# Refuse to delete a profile still referenced by interfaces{}/bonds{} in
# host_vars/group_vars (same guard as delete_bgp_profile): the templates
# silently skip a dangling sw_port_profile ref, stripping the port's whole
# bridge stanza on the next deploy.
in_use = _scan_port_profile_refs(f"{ansible_dir}/inventory", yaml, profile_name)
if in_use:
    print(json.dumps({
        'success': False,
        'error': f'Port profile {profile_name} is still in use by {len(in_use)} port(s)',
        'in_use': in_use
    }))
    sys.exit(0)
_refuse_unwritable(f"{ansible_dir}/inventory", [], profile_name)
_broken = _broken_file_problem(f"{ansible_dir}/inventory", yaml, profile_name)
if _broken:
    print(json.dumps({'success': False, 'error': 'Port profile ' + _broken}))
    sys.exit(0)

# The comment lines that follow the profile introduce the one after it and
# stay, and the last profile leaves a plain empty mapping (an emptied block
# under a comment line is written as {} at column 0, which no YAML parser
# reads back). The write is read back before it replaces the file.
_yaml_drop(config, 'sw_port_profiles', [profile_name])
_atomic_write_many(yaml, [(config, port_file)])

_note = _not_written_note(f"{ansible_dir}/inventory", {}, profile_name)
print(json.dumps(dict({'success': True, 'deleted': profile_name}, **({'warning': _note} if _note else {}))))
PYTHON
}

# Create VLAN - adds to vlan_profiles.yaml and sw_port_profiles.yaml
create_vlan() {
    acquire_lock
    # Read POST data
    read_post_body
    export POST_DATA

    python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
$NFA_VLAN_CHECK_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys
from datetime import datetime

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
vlan_profiles_file = f"{ansible_dir}/inventory/group_vars/all/vlan_profiles.yaml"
port_profiles_file = f"{ansible_dir}/inventory/group_vars/all/sw_port_profiles.yaml"

try:
    # Parse POST data
    data = json.loads(os.environ.get('POST_DATA') or '{}')
    
    vlan_id = int(data.get('vlan_id'))
    profile_name = data.get('profile_name', f'VLAN_{vlan_id}')
    if not re.match(r'^[A-Za-z0-9_.-]+$', str(profile_name)):
        print(json.dumps({'success': False, 'error': 'Invalid profile name (allowed: letters, digits, _ . -)'}))
        sys.exit(0)
    description = data.get('description', '')
    l2vni = data.get('l2vni', 100000 + vlan_id)
    stp_bpduguard = data.get('stp_bpduguard', True)
    
    # SVI/L3 configuration
    svi_enabled = data.get('svi_enabled', False)
    vrf = data.get('vrf', 'default') if svi_enabled else None
    vrr_enabled = data.get('vrr_enabled', False) if svi_enabled else False
    vrr_vip = data.get('vrr_vip', '')
    even_ip = data.get('even_ip', '')
    odd_ip = data.get('odd_ip', '')
    vrr_vmac = data.get('vrr_vmac', '')
    gateway_ip = data.get('gateway_ip', '')
    
    # Validate VLAN ID
    if vlan_id < 1 or vlan_id > 4094:
        print(json.dumps({'success': False, 'error': 'VLAN ID must be between 1 and 4094'}))
        sys.exit(0)

    # Validate L2VNI and the SVI fields the templates render raw
    l2vni = _v_int_range(l2vni, 1, 16777215)
    if l2vni is None:
        print(json.dumps({'success': False, 'error': 'Invalid L2VNI (must be 1-16777215)'}))
        sys.exit(0)
    if svi_enabled:
        if not _v_name(vrf):
            print(json.dumps({'success': False, 'error': 'Invalid VRF name'}))
            sys.exit(0)
        for _label, _ipval in (('gateway IP', gateway_ip), ('VRR VIP', vrr_vip), ('even IP', even_ip), ('odd IP', odd_ip)):
            if _ipval and _v_ip_interface(_ipval) is None:
                print(json.dumps({'success': False, 'error': f'Invalid {_label}: {_ipval}'}))
                sys.exit(0)
        if vrr_vmac and not _v_mac(vrr_vmac):
            print(json.dumps({'success': False, 'error': f'Invalid VRR VMAC: {vrr_vmac}'}))
            sys.exit(0)

    # Load existing vlan_profiles
    vlan_config = {}
    if os.path.exists(vlan_profiles_file):
        with open(vlan_profiles_file, 'r') as f:
            vlan_config = yaml.load(f) or {}
    
    if 'vlan_profiles' not in vlan_config:
        vlan_config['vlan_profiles'] = {}
    
    # Check if VLAN profile already exists
    if profile_name in vlan_config['vlan_profiles']:
        print(json.dumps({'success': False, 'error': f'VLAN profile {profile_name} already exists'}))
        sys.exit(0)
    
    # Check if VLAN ID already used
    for pname, pdata in vlan_config['vlan_profiles'].items():
        if pdata and 'vlans' in pdata:
            if vlan_id in pdata['vlans'] or str(vlan_id) in pdata['vlans']:
                print(json.dumps({'success': False, 'error': f'VLAN ID {vlan_id} already exists in profile {pname}'}))
                sys.exit(0)
    
    # An L2VNI maps exactly one VLAN id and an SVI subnet one VLAN id per VRF,
    # in the profiles and in host-level vlan_unique
    _defs = _vc_vlan_defs(vlan_config['vlan_profiles'], _vc_hosts(ansible_dir, yaml))
    _clash = _vc_vni_conflict(l2vni, vlan_id, _defs)
    if _clash:
        print(json.dumps({'success': False, 'error': _clash + '. Pick another L2VNI.'}))
        sys.exit(0)
    _owners = _vlan_vni_owners(os.path.join(ansible_dir, 'inventory'))
    _clash = _server_vlan_error(_owners, None if data.get('device') else vlan_id, l2vni)
    if _clash:
        print(json.dumps({'success': False, 'error': _clash + '. Nothing was created.'}))
        sys.exit(0)
    if svi_enabled:
        _clash = _vc_address_problem('', vrr_vip, even_ip, odd_ip) or _vc_half_pair(even_ip, odd_ip) if vrr_enabled else _vc_address_problem(gateway_ip, '', '', '')
        if _clash:
            print(json.dumps({'success': False, 'error': _clash + '. Nothing was created.'}))
            sys.exit(0)
        _clash = _vc_subnet_conflict([vrr_vip, even_ip, odd_ip] if vrr_enabled else [gateway_ip], vrf, vlan_id, _defs)
        if _clash:
            print(json.dumps({'success': False, 'error': _clash + '. Two VLANs cannot share a subnet in one VRF.'}))
            sys.exit(0)

    # Build VLAN entry
    vlan_entry = {
        'description': description,
        'l2vni': l2vni
    }
    
    # Add VRF and IP info only if SVI is enabled
    if svi_enabled:
        vlan_entry['vrf'] = vrf
        vlan_entry['ipv6'] = False  # Always disabled
        
        if vrr_enabled:
            # VRR mode with VIP and Even/Odd IPs
            if vrr_vip:
                vlan_entry['vrr_vip'] = vrr_vip
            if even_ip:
                vlan_entry['even_ip'] = even_ip
            if odd_ip:
                vlan_entry['odd_ip'] = odd_ip
            if vrr_vmac:
                vlan_entry['vrr_vmac'] = vrr_vmac
        else:
            # Single gateway IP mode
            if gateway_ip:
                vlan_entry['ip'] = gateway_ip
    
    # Build profile entry
    profile_entry = {
        'vrr': {'state': vrr_enabled if svi_enabled else False},
        'vlans': {vlan_id: vlan_entry}
    }
    
    # Add to vlan_profiles
    _yaml_set(vlan_config['vlan_profiles'], profile_name, profile_entry)

    # Created for one device (Fabric Config): a profile that device would
    # refuse is not created, so no profile is left behind that no device uses
    if data.get('device'):
        _problems = _vc_new_profile_problems(ansible_dir, yaml, data.get('device'), profile_name, vlan_config['vlan_profiles'])
        if _problems:
            print(json.dumps({'success': False, 'error': '; '.join(_problems) + '. Nothing was created.'}))
            sys.exit(0)

    # Load existing port_profiles BEFORE any write: a corrupt/unreadable
    # sw_port_profiles.yaml must fail the whole action while it is still
    # retryable (nothing persisted yet)
    port_config = {}
    if os.path.exists(port_profiles_file):
        with open(port_profiles_file, 'r') as f:
            port_config = yaml.load(f) or {}

    if 'sw_port_profiles' not in port_config:
        port_config['sw_port_profiles'] = {}

    # Create ACCESS_VLAN_{id} profile. One that is already there is left as
    # it is, and the reply says so: it was not made for this VLAN.
    access_profile_name = f'ACCESS_VLAN_{vlan_id}'
    _writes = [(vlan_config, vlan_profiles_file)]
    _port_profile_created = access_profile_name not in port_config['sw_port_profiles']
    if _port_profile_created:
        _yaml_set(port_config['sw_port_profiles'], access_profile_name, {
            'description': description,
            'sw_port_mode': 'access',
            'access_vlan': vlan_id,
            'stp_bpduguard': stp_bpduguard
        })
        _writes.append((port_config, port_profiles_file))
    if not os.path.exists(vlan_profiles_file):
        _begin_file(vlan_profiles_file, 'vlan_profiles')
    # The VLAN does not need the port profile
    _no_port_profile = _begin_problem(port_profiles_file, 'sw_port_profiles') if _port_profile_created and not os.path.exists(port_profiles_file) else None
    if _no_port_profile:
        _writes.pop()
        _no_port_profile = f'Port profile {access_profile_name} was not created. {_no_port_profile}'

    # Two-phase commit: both files are staged first, renamed only after both
    # dumps succeeded
    _atomic_write_many(yaml, _writes)

    _note = '. '.join(filter(None, (_l3vni_vlan_note(_owners, [vlan_id]), _no_port_profile)))
    print(json.dumps(dict({
        'success': True,
        'message': f'VLAN {vlan_id} created successfully',
        'vlan_profile': profile_name,
        'port_profile': None if _no_port_profile else access_profile_name,
        'port_profile_created': _port_profile_created and not _no_port_profile
    }, **({'warning': _note} if _note else {}))))

except json.JSONDecodeError as e:
    print(json.dumps({'success': False, 'error': f'Invalid JSON: {str(e)}'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
}

# Get list of VRFs for dropdown
get_vrfs() {
    python3 << 'PYTHON'
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
import tempfile
import shutil
import os
import glob

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
vlan_profiles_file = f"{ansible_dir}/inventory/group_vars/all/vlan_profiles.yaml"

vrfs = set(['default'])
defined = set(['default'])

# The host_vars and group_vars files are only read here: PyYAML, as Ansible
# reads them, taking the tags Ansible adds (!vault, !unsafe). The round-trip
# loader is many times slower, which adds up over every host file; it is the
# fallback for a file PyYAML rejects.
def _load_ro(_path):
    try:
        import yaml as _pyyaml
        class _RoLoader(getattr(_pyyaml, 'CSafeLoader', _pyyaml.SafeLoader)):
            pass
        def _any_tag(_ld, _suffix, _node):
            if isinstance(_node, _pyyaml.MappingNode):
                return _ld.construct_mapping(_node, deep=True)
            if isinstance(_node, _pyyaml.SequenceNode):
                return _ld.construct_sequence(_node, deep=True)
            return _ld.construct_scalar(_node)
        _RoLoader.add_multi_constructor('!', _any_tag)
        with open(_path, 'r') as f:
            return _pyyaml.load(f, Loader=_RoLoader) or {}
    except Exception:
        with open(_path, 'r') as f:
            return yaml.load(f) or {}

try:
    # A VRF exists when a device defines it (host_vars may use either
    # extension; .yaml wins when both exist). vxlan_int only maps a VRF name
    # to its L3VNI VLAN and does not show that any device has the VRF.
    host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')
    seen_hosts = set()
    for host_file in glob.glob(os.path.join(host_vars_dir, '*.yaml')) + glob.glob(os.path.join(host_vars_dir, '*.yml')):
        hostname = os.path.basename(host_file).rsplit('.', 1)[0]
        if hostname in seen_hosts:
            continue
        seen_hosts.add(hostname)
        try:
            host_data = _load_ro(host_file)
        except Exception:
            continue
        device_vrfs = host_data.get('vrfs') if hasattr(host_data, 'get') else None
        if hasattr(device_vrfs, 'keys'):
            defined.update(str(v) for v in device_vrfs.keys())
    # An inventory may define vrfs per group instead of per host: the devices
    # of that group have those VRFs, as assign-vlans assumes as well
    group_vars_dir = os.path.join(ansible_dir, 'inventory', 'group_vars')
    for group_file in glob.glob(os.path.join(group_vars_dir, '**', '*.yaml'), recursive=True) + glob.glob(os.path.join(group_vars_dir, '**', '*.yml'), recursive=True):
        try:
            group_data = _load_ro(group_file)
        except Exception:
            continue
        group_vrfs = group_data.get('vrfs') if hasattr(group_data, 'get') else None
        if hasattr(group_vrfs, 'keys'):
            defined.update(str(v) for v in group_vrfs.keys())
    vrfs.update(defined)

    # A VRF that an existing VLAN profile carries stays listed, so the edit
    # dialogs can show it; undefined_vrfs names those no device defines
    if os.path.exists(vlan_profiles_file):
        with open(vlan_profiles_file, 'r') as f:
            config = yaml.load(f) or {}
        
        if 'vlan_profiles' in config:
            for profile in config['vlan_profiles'].values():
                if profile and 'vlans' in profile:
                    for vlan in profile['vlans'].values():
                        if vlan and 'vrf' in vlan and vlan['vrf']:
                            vrfs.add(str(vlan['vrf']))
    
    print(json.dumps({
        'success': True,
        'vrfs': sorted(list(vrfs)),
        'undefined_vrfs': sorted(list(vrfs - defined))
    }))

except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
}

delete_vlan() {
    acquire_lock
    # Read POST data
    read_post_body
    export POST_DATA

    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import glob
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

# Parse POST data
data = json.loads(os.environ.get('POST_DATA') or '{}')

profile_name = data.get('profile_name', '')

if not profile_name:
    print(json.dumps({'success': False, 'error': 'Profile name is required'}))
    sys.exit(0)

# Paths
ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
inventory_base = os.path.join(ansible_dir, 'inventory')
vlan_profiles_file = os.path.join(inventory_base, 'group_vars', 'all', 'vlan_profiles.yaml')
port_profiles_file = os.path.join(inventory_base, 'group_vars', 'all', 'sw_port_profiles.yaml')

# Load vlan_profiles
vlan_config = {}
if os.path.exists(vlan_profiles_file):
    with open(vlan_profiles_file, 'r') as f:
        vlan_config = yaml.load(f) or {}

if 'vlan_profiles' not in vlan_config or profile_name not in vlan_config['vlan_profiles']:
    print(json.dumps({'success': False, 'error': f'VLAN profile {profile_name} not found'}))
    sys.exit(0)

# Get ALL VLAN IDs (a profile can carry several VLANs; each has its own
# ACCESS_VLAN_{id} port profile to cascade-delete)
vlan_ids = []
profile_data = vlan_config['vlan_profiles'][profile_name]
if profile_data and 'vlans' in profile_data:
    vlan_ids = list(profile_data['vlans'].keys())

# Refuse while a device that carries the profile still uses a VLAN that only
# this profile defines on it (the unassign-vlan rule, for every device the
# delete cascades to): its access ports, whatever their port profile is
# called, and its DHCP entries would keep naming a VLAN / SVI the bridge no
# longer has, and neither the role preflight nor nv-validate reports that.
# The cascade also takes the profile out of a group_vars list, so a device
# that can have the profile from such a list is judged the same way.
try:
    _port_profiles = _read_inventory_yaml(yaml, port_profiles_file, profile_name).get('sw_port_profiles')
except Exception:
    _port_profiles = None
if not hasattr(_port_profiles, 'get'):
    _port_profiles = {}
_group_lists = _group_vlan_template_lists(inventory_base, yaml, profile_name)
# Ports and bonds can also be defined in a group_vars file (written by hand:
# NFA writes them to host_vars only). They count for the devices of that group,
# for all where the groups cannot be told, and for the sections (interfaces,
# bonds) a device does not define itself: its own replaces the one of the group.
_host_files = _iter_inventory_var_files(inventory_base, _include_group_vars=False)
_group_ports = []
for _gp in sorted(_iter_inventory_var_files(inventory_base, _exclude=(vlan_profiles_file, port_profiles_file))):
    if _gp in _host_files:
        continue
    try:
        try:
            _gcfg = _load_inventory_yaml(_gp)
        except Exception:
            with open(_gp, 'r') as _gh:
                _gcfg = yaml.load(_gh) or {}
    except Exception:
        continue
    _gsect = {_s: _gcfg[_s] for _s in ('interfaces', 'bonds')
              if hasattr(_gcfg, 'get') and hasattr(_gcfg.get(_s), 'items')}
    if _gsect:
        _group_ports.append((os.path.relpath(_gp, inventory_base), _gsect))
def _devices():
    _own = [os.path.basename(_hv).rsplit('.', 1)[0] for _hv in _host_files]
    for _name, _hv in zip(_own, _host_files):
        try:
            yield _name, _read_inventory_yaml(yaml, _hv, profile_name)
        except Exception:
            continue
    # Those with a folder of their own, or with nothing but what their groups set
    yield from _other_devices(inventory_base, _own)
def _counts(_file):
    # Whether a file of group_vars, or of host_vars/<device>/, is one of _device
    _parts = _file.split(os.sep)
    if _parts[0] == 'host_vars':
        return _group_var_name(_parts) == _device
    _member = _inventory_host_groups(inventory_base, _device)
    return _member is None or _group_var_name(_parts) in _member
_still_used = []
for _device, _hcfg in _devices():
    _vt = _hcfg.get('vlan_templates') if hasattr(_hcfg, 'get') else None
    _via = {}
    if isinstance(_vt, list) and profile_name in _vt:
        _orphaned = _vlans_orphaned_by_unassign(_hcfg, vlan_config['vlan_profiles'], profile_name, _all=True)
    else:
        _via = _vlans_only_from_group_lists(_hcfg, vlan_config['vlan_profiles'], profile_name, [_list for _list in _group_lists if _counts(_list[0])])
        _orphaned = set(_via)
    _ports, _services = _host_vlan_users(_with_inherited(inventory_base, _device, _hcfg, 'dhcp_relay', 'dhcp_relay6', 'dhcp_server'), _port_profiles, _orphaned)
    for _gfile, _gsect in _group_ports if _orphaned else ():
        if not _counts(_gfile):
            continue
        _inherited = {_s: _c for _s, _c in _gsect.items() if not hasattr(_hcfg, 'get') or _s not in _hcfg}
        _ports += [dict(_p, file=_gfile) for _p in _host_vlan_users(_inherited, _port_profiles, _orphaned)[0]]
    if _ports or _services:
        _still_used.append({'device': _device, 'ports': _ports, 'services': _services})
        if _via:
            _still_used[-1]['group_files'] = sorted(set(_gf for _gfs in _via.values() for _gf in _gfs))
if _still_used:
    _still_used.sort(key=lambda _u: _u['device'])
    _labels = []
    _advice = []
    for _u in _still_used:
        _parts = []
        if 'group_files' in _u:
            _parts.append('via ' + ', '.join(_u['group_files']))
        if _u['ports']:
            _text, _first = _port_users(_u['ports'])
            _parts.append(_text)
            _advice += [_a for _a in _first if _a not in _advice]
        if _u['services']:
            _parts.append(_ref_summary(_u['services']))
        _labels.append(_u['device'] + ' (' + '; '.join(_parts) + ')')
    if any(_u['services'] for _u in _still_used):
        _advice.append('take the SVI out of the DHCP entries')
    _advice = ' and '.join(_advice) + ' first.'
    print(json.dumps({
        'success': False,
        'error': f'Cannot delete VLAN profile {profile_name}: {len(_still_used)} device(s) would lose a VLAN they still use: '
                 + _ref_summary(_labels, 5) + '. ' + _advice[0].upper() + _advice[1:],
        'references': _still_used
    }))
    sys.exit(0)

_refuse_unwritable(inventory_base, _vlan_template_files(inventory_base, yaml, profile_name), profile_name)
_broken = _broken_file_problem(inventory_base, yaml, profile_name)
if _broken:
    print(json.dumps({'success': False, 'error': 'VLAN profile ' + _broken}))
    sys.exit(0)

# Delete from vlan_profiles. The comment lines that follow the profile
# introduce the one after it and stay in the file.
_yaml_drop(vlan_config, 'vlan_profiles', [profile_name])

def _vlan_still_defined_by(_want):
    # Where a VLAN ID is still defined once the profile is gone: another VLAN
    # profile, or a vlan_unique group of a host or group file
    for _on, _od in vlan_config['vlan_profiles'].items():
        if _want in _profile_vlan_ids(_od):
            return 'VLAN profile ' + str(_on)
    _hv_dir = os.path.join(inventory_base, 'host_vars')
    for _vf in sorted(_iter_inventory_var_files(inventory_base, _exclude=(vlan_profiles_file, port_profiles_file))):
        try:
            try:
                _vcfg = _load_inventory_yaml(_vf)
            except Exception:
                with open(_vf, 'r') as _vh:
                    _vcfg = yaml.load(_vh) or {}
        except Exception:
            continue
        _vu = _vcfg.get('vlan_unique') if hasattr(_vcfg, 'get') else None
        if hasattr(_vu, 'values') and any(_want in _profile_vlan_ids(_gc) for _gc in _vu.values()):
            if os.path.dirname(_vf) == _hv_dir:
                return 'vlan_unique of ' + os.path.basename(_vf).rsplit('.', 1)[0]
            return 'vlan_unique in ' + os.path.relpath(_vf, inventory_base)
    return None

# Load the corresponding port profile(s) - one per VLAN ID - BEFORE writing
# vlan_profiles, so a parse error aborts before any file was mutated
port_profile_deleted = False
port_profile_name = None
port_config = {}
_pp_gone = []
_pp_kept = []
if vlan_ids:
    port_profile_name = f'ACCESS_VLAN_{vlan_ids[0]}'

    if os.path.exists(port_profiles_file):
        with open(port_profiles_file, 'r') as f:
            port_config = yaml.load(f) or {}

    # The ACCESS_VLAN_{id} profile of a VLAN goes with it only when it is the
    # one create-vlan writes and nothing else needs it. It stays, and the
    # reply says why, when a port or bond still names it (the templates skip
    # a dangling sw_port_profile and strip the bridge stanza of that port),
    # when it is not what create-vlan writes (made or edited by hand), or
    # when the VLAN ID is still defined elsewhere in the inventory. A port
    # profile that stays is no reason to keep the VLAN profile: the devices
    # that would lose a VLAN they use, on a port of their own or of a
    # group_vars file, are refused above.
    _pp_all = port_config.get('sw_port_profiles') if hasattr(port_config, 'get') else None
    for _vid in vlan_ids:
        _pp = f'ACCESS_VLAN_{_vid}'
        if not hasattr(_pp_all, 'get') or _pp not in _pp_all:
            continue
        _pd = _pp_all[_pp]
        _extra = sorted(str(_k) for _k in _pd.keys()
                        if _k not in ('description', 'sw_port_mode', 'access_vlan', 'stp_bpduguard')) if hasattr(_pd, 'keys') else []
        _users = _scan_port_profile_refs(inventory_base, yaml, _pp)
        if _users:
            _why = f'it is still used by {len(_users)} port(s)'
        elif _extra:
            _why = 'it has settings Create VLAN does not write (' + ', '.join(_extra) + ')'
        elif not hasattr(_pd, 'get') or _pd.get('sw_port_mode') != 'access' or str(_pd.get('access_vlan')) != str(_vid):
            _why = f'it is not an access profile for VLAN {_vid}'
        else:
            _where = _vlan_still_defined_by(int(_vid)) if str(_vid).isdigit() else None
            _why = f'VLAN {_vid} is still defined by {_where}' if _where else None
        if _why:
            _pp_kept.append({'profile': _pp, 'reason': _why})
        else:
            _pp_gone.append(_pp)
    if _pp_gone:
        _yaml_drop(port_config, 'sw_port_profiles', _pp_gone)
        port_profile_name = _pp_gone[0]

# Two-phase commit: stage both dumps, rename only after every dump succeeded
_writes = [(vlan_config, vlan_profiles_file)]
if _pp_gone:
    _writes.append((port_config, port_profiles_file))
_atomic_write_many(yaml, _writes)
if _pp_gone:
    port_profile_deleted = True

# Cascade: remove the deleted profile from vlan_templates in every inventory
# var file (host_vars *.yaml/*.yml + group_vars) so no dangling refs are left.
updated_hosts = []
update_errors = {}
host_vars_dir = os.path.join(inventory_base, 'host_vars')
_group_templates = _vlan_templates_in_group_vars(inventory_base)
for hv in _iter_inventory_var_files(inventory_base, _exclude=(vlan_profiles_file, port_profiles_file)):
    try:
        hv_cfg = _load_if_named(yaml, hv, profile_name)
    except OSError:
        continue    # _not_written_note names it
    except Exception as _we:
        update_errors[os.path.relpath(hv, inventory_base)] = _why_not_read(_we)
        continue
    if not hasattr(hv_cfg, 'get'):
        continue
    templates = hv_cfg.get('vlan_templates')
    if not isinstance(templates, list) or profile_name not in templates:
        continue
    templates = [_t for _t in templates if _t != profile_name]
    # A host list this empties goes with it, unless group_vars set
    # vlan_templates: there the empty list overrides the inherited one.
    # _yaml_keep leaves the comment lines that follow the list in the file.
    _yaml_keep(hv_cfg, 'vlan_templates', templates,
               os.path.dirname(hv) == host_vars_dir and not _group_templates)
    _hpath = ''
    try:
        _hfd, _hpath = tempfile.mkstemp(dir=os.path.dirname(hv), suffix='.tmp')
        _nfa_mode_floor(_hfd, hv)
        with os.fdopen(_hfd, 'w') as _hf:
            yaml.dump(hv_cfg, _hf)
        shutil.move(_hpath, hv)
        if os.path.dirname(hv) == host_vars_dir:
            updated_hosts.append(os.path.basename(hv).rsplit('.', 1)[0])
        else:
            updated_hosts.append(os.path.relpath(hv, inventory_base))
    except Exception as _we:
        if os.path.exists(_hpath): os.unlink(_hpath)
        update_errors[os.path.relpath(hv, inventory_base)] = str(_we)

_resp = {
    'success': True,
    'profile_name': profile_name,
    'port_profile': port_profile_name,
    'port_profile_deleted': port_profile_deleted,
    'updated_hosts': updated_hosts
}
if _pp_kept:
    _resp['port_profiles_kept'] = _pp_kept
if update_errors:
    _resp['update_errors'] = update_errors
_note = _not_written_note(inventory_base, update_errors, profile_name)
if _note:
    _resp['warning'] = _note
print(json.dumps(_resp))
PYTHON
}

assign_vlans() {
    acquire_lock
    # Read POST data
    read_post_body
    export POST_DATA

    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_VLAN_CHECK_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

# Parse POST data
data = json.loads(os.environ.get('POST_DATA') or '{}')
vlans = data.get('vlans', [])
ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
inventory_base = os.path.join(ansible_dir, 'inventory')
_vlan_profiles_file = os.path.join(inventory_base, 'group_vars', 'all', 'vlan_profiles.yaml')

# What the group files say is read once for all devices of a request
_kept = {}
def _once(_what, _read):
    if _what not in _kept:
        _kept[_what] = _read()
    return _kept[_what]

def _profiles_as_written():
    with open(_vlan_profiles_file, 'r') as f:
        return (yaml.load(f) or {}).get('vlan_profiles') or {}

def _assign(device):
    if not device:
        return {'success': False, 'error': 'Device name is required'}

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
        return {'success': False, 'error': 'Invalid device name'}

    if not vlans:
        return {'success': False, 'error': 'No VLANs selected'}

    # Path to host_vars
    host_vars_file = os.path.join(inventory_base, 'host_vars', device + '.yaml')

    if not os.path.exists(host_vars_file):
        # Also try without .yaml
        host_vars_file = os.path.join(inventory_base, 'host_vars', device + '.yml')

    # Load host_vars or create empty config
    host_config = {}
    if os.path.exists(host_vars_file):
        with open(host_vars_file, 'r') as f:
            host_config = yaml.load(f) or {}
    elif _v_unknown_devices([device]):
        return {'success': False, 'error': f'Unknown device: {device}'}
    else:
        # Create new file with .yaml extension
        host_vars_file = os.path.join(inventory_base, 'host_vars', device + '.yaml')

    # A profile this device cannot render is refused with the reason; nothing is
    # written unless every requested profile fits
    if not isinstance(vlans, list) or any(not isinstance(v, str) or not v for v in vlans):
        return {'success': False, 'error': 'vlans must be a list of VLAN profile names'}
    _vlan_profiles = {}
    if os.path.exists(_vlan_profiles_file):
        _vlan_profiles = _once('read', lambda: _vc_load_ro(_vlan_profiles_file, yaml).get('vlan_profiles') or {})
        _templates = host_config.get('vlan_templates') if hasattr(host_config, 'get') else None

        def _same_for_both_loaders(_name):
            # Not so for a name or a VRF such as NO or 010, which is another type
            # for PyYAML, and for a profile with nothing in it
            _profile = _vlan_profiles.get(_name) if isinstance(_name, str) else None
            _defs = _profile.get('vlans') if hasattr(_profile, 'get') else None
            return hasattr(_defs, 'values') and all(
                isinstance(_def.get('vrf', ''), str) for _def in _defs.values() if hasattr(_def, 'get'))

        if not all(_same_for_both_loaders(v) for v in vlans + (list(_templates) if isinstance(_templates, list) else [])):
            _vlan_profiles = _once('read for writing', _profiles_as_written)
    _taken = _inherited_problem(inventory_base, device, host_config, 'vlan_templates')
    _problems = [_taken] if _taken else _vc_assign_problems(device, host_config, vlans, _vlan_profiles, _inherited_vars(inventory_base, device))
    if _problems:
        return {'success': False, 'error': '; '.join(_problems)}

    # Add VLANs to vlan_templates. A key without a value (every entry commented
    # out) is no templates for the role and the empty list here.
    if host_config.get('vlan_templates') is None:
        host_config['vlan_templates'] = []

    # Add new VLANs (avoid duplicates). A stored list is extended as a copy and
    # written back through _yaml_set, which keeps the comment lines that follow
    # the list behind it.
    _templates = host_config['vlan_templates']
    if isinstance(_templates, list):
        _templates = list(_templates)
    added = []
    for vlan in vlans:
        if vlan not in _templates:
            _templates.append(_nfa_yaml11_ref(yaml, 'vlan_profiles', vlan))
            added.append(vlan)
    if added:
        _yaml_set(host_config, 'vlan_templates', _templates)

    # Save host_vars
    os.makedirs(os.path.dirname(host_vars_file), exist_ok=True)
    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(host_vars_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, host_vars_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            yaml.dump(host_config, _tmp_f)
        shutil.move(_tmp_path, host_vars_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise

    return {
        'success': True,
        'device': device,
        'added_vlans': added,
        'total_vlans': len(host_config['vlan_templates'])
    }

print(json.dumps(_v_each_device(data, _assign)))
PYTHON
}

unassign_vlan() {
    acquire_lock
    # Read POST data
    read_post_body
    export POST_DATA

    python3 << PYTHON
$NFA_JSON_EXCEPTHOOK_DEF
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

# Parse POST data
data = json.loads(os.environ.get('POST_DATA') or '{}')

device = data.get('device', '')
vlan = data.get('vlan', '')

if not device:
    print(json.dumps({'success': False, 'error': 'Device name is required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

if not vlan:
    print(json.dumps({'success': False, 'error': 'VLAN name is required'}))
    sys.exit(0)

# Path to host_vars
ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
inventory_base = os.path.join(ansible_dir, 'inventory')
host_vars_file = os.path.join(inventory_base, 'host_vars', device + '.yaml')

# Try .yaml first, then .yml
if not os.path.exists(host_vars_file):
    host_vars_file = os.path.join(inventory_base, 'host_vars', device + '.yml')

_taken = _not_the_file_of_ansible(inventory_base, device, f'VLAN {vlan}', 'Remove') if os.path.exists(host_vars_file) else None
if _taken:
    print(json.dumps({'success': False, 'error': _taken + '. Nothing was changed'}))
    sys.exit(0)

# Load host_vars (create empty if doesn't exist)
host_config = {}
if os.path.exists(host_vars_file):
    with open(host_vars_file, 'r') as f:
        host_config = yaml.load(f) or {}
else:
    # File doesn't exist - check if we should create it
    # Use .yaml extension for new files
    host_vars_file = os.path.join(inventory_base, 'host_vars', device + '.yaml')
    host_config = {}

# Check if VLAN is in vlan_templates
if not isinstance(host_config.get('vlan_templates'), list) or vlan not in host_config['vlan_templates']:
    print(json.dumps({'success': False, 'error': f'VLAN {vlan} not found in device config (may be inherited from group_vars)'}))
    sys.exit(0)

# Refuse while the device still uses a VLAN that only this profile defines on
# it: its access ports and DHCP entries would keep naming a VLAN / SVI the
# bridge no longer has, and neither the role preflight nor nv-validate
# reports that. Its ports may be those of a group.
_with_groups = {_k: _value for _k, (_value, _file, _sure) in _inherited_vars(inventory_base, device).items() if _sure}
_with_groups.update(host_config)
_orphaned = _vlans_orphaned_by_unassign(
    _with_groups, _load_group_all(inventory_base, yaml, 'vlan_profiles.yaml', 'vlan_profiles'), vlan)
_ports, _services = _host_vlan_users(
    _with_groups, _load_group_all(inventory_base, yaml, 'sw_port_profiles.yaml', 'sw_port_profiles'), _orphaned)
if _ports or _services:
    _used = sorted(_v for _v in _orphaned
                   if any(_p['vlan'] == _v for _p in _ports)
                   or any(_s.endswith(f'(vlan{_v})') for _s in _services))
    _users = []
    _advice = []
    if _ports:
        _text, _advice = _port_users(_ports)
        _users.append(_text)
    if _services:
        _users.append(_ref_summary(_services))
        _advice.append('take the SVI out of the DHCP entries')
    _advice = ' and '.join(_advice) + ' first.'
    print(json.dumps({
        'success': False,
        'error': f'Cannot remove VLAN profile {vlan} from {device}: VLAN ' + ', '.join(str(_v) for _v in _used)
                 + ' would no longer exist on this device but is still used by ' + '; '.join(_users)
                 + '. ' + _advice[0].upper() + _advice[1:],
        'references': {'ports': _ports, 'services': _services}
    }))
    sys.exit(0)

# Remove VLAN from vlan_templates. A list this empties goes with it, unless
# group_vars set vlan_templates: there the empty list overrides what the
# device would inherit, and stays. _yaml_keep leaves the comment lines that
# follow the list in the file.
_templates = list(host_config['vlan_templates'])
_templates.remove(vlan)
_yaml_keep(host_config, 'vlan_templates', _templates,
           not _templates and not _vlan_templates_in_group_vars(inventory_base))

# Save host_vars
_tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(host_vars_file), suffix='.tmp')
_nfa_mode_floor(_tmp_fd, host_vars_file)
try:
    with os.fdopen(_tmp_fd, 'w') as _tmp_f:
        yaml.dump(host_config, _tmp_f)
    shutil.move(_tmp_path, host_vars_file)
except:
    if os.path.exists(_tmp_path): os.unlink(_tmp_path)
    raise

print(json.dumps({
    'success': True,
    'device': device,
    'removed_vlan': vlan
}))
PYTHON
}

update_vlan() {
    acquire_lock
    # Read POST data
    read_post_body
    export POST_DATA

    python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
$NFA_VLAN_CHECK_DEF
import copy
import json
import re
import glob
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    # Parse POST data
    data = json.loads(os.environ.get('POST_DATA') or '{}')

    original_name = data.get('original_name', '')
    profile_name = data.get('profile_name', original_name)
    vlan_id = data.get('vlan_id')
    description = data.get('description', '')
    l2vni = data.get('l2vni')
    svi_enabled = data.get('svi_enabled', False)
    vrr_enabled = data.get('vrr_enabled', False)
    vrf = data.get('vrf', 'default')
    vrr_vip = data.get('vrr_vip', '')
    even_ip = data.get('even_ip', '')
    odd_ip = data.get('odd_ip', '')
    vrr_vmac = data.get('vrr_vmac', '')
    gateway_ip = data.get('gateway_ip', '')

    if not original_name:
        print(json.dumps({'success': False, 'error': 'Original profile name is required'}))
        sys.exit(0)

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(profile_name)):
        print(json.dumps({'success': False, 'error': 'Invalid profile name (allowed: letters, digits, _ . -)'}))
        sys.exit(0)

    # Validate the SVI fields the templates render raw (same as create_vlan)
    if svi_enabled:
        if not _v_name(vrf):
            print(json.dumps({'success': False, 'error': 'Invalid VRF name'}))
            sys.exit(0)
        for _label, _ipval in (('gateway IP', gateway_ip), ('VRR VIP', vrr_vip), ('even IP', even_ip), ('odd IP', odd_ip)):
            if _ipval and _v_ip_interface(_ipval) is None:
                print(json.dumps({'success': False, 'error': f'Invalid {_label}: {_ipval}'}))
                sys.exit(0)
        if vrr_vmac and not _v_mac(vrr_vmac):
            print(json.dumps({'success': False, 'error': f'Invalid VRR VMAC: {vrr_vmac}'}))
            sys.exit(0)

    # Paths
    ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
    inventory_base = os.path.join(ansible_dir, 'inventory')
    vlan_profiles_file = os.path.join(inventory_base, 'group_vars', 'all', 'vlan_profiles.yaml')

    _conflict = _v_revision_conflict(vlan_profiles_file, data.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    # Load vlan_profiles
    vlan_config = {}
    if os.path.exists(vlan_profiles_file):
        with open(vlan_profiles_file, 'r') as f:
            vlan_config = yaml.load(f) or {}

    if 'vlan_profiles' not in vlan_config or original_name not in vlan_config['vlan_profiles']:
        print(json.dumps({'success': False, 'error': f'VLAN profile {original_name} not found'}))
        sys.exit(0)

    is_rename = profile_name != original_name

    # Reject rename onto an already-existing profile (mirror create_vlan guard)
    if is_rename and profile_name in vlan_config['vlan_profiles']:
        print(json.dumps({'success': False, 'error': f'VLAN profile {profile_name} already exists'}))
        sys.exit(0)

    # Get existing profile data
    existing = vlan_config['vlan_profiles'][original_name]
    _stored_profile = copy.deepcopy(existing)
    _all_hosts = _vc_hosts(ansible_dir, yaml)
    _all_hosts += _other_devices(inventory_base, [_h for _h, _hcfg in _all_hosts])

    # The devices this change reaches, whichever page it is made on, also those
    # that have the VLAN from the list of a group
    def _templates(_h, _hcfg):
        _list = _host_var(inventory_base, _h, _hcfg, 'vlan_templates')
        return _list if isinstance(_list, list) else []
    _users = [(_h, _hcfg) for _h, _hcfg in _all_hosts if original_name in _templates(_h, _hcfg)]
    existing_vlans = existing.get('vlans', {}) or {}
    l3_lock = ''
    rename_only = False
    _kept_note = ''

    # Range / multi-VLAN profiles: vlan_id arrives null. Never build a null key
    # or compute '100000 + None'. Only a rename is supported for these.
    if vlan_id is None:
        if not is_rename:
            print(json.dumps({'success': False, 'error': 'Range/multi-VLAN profiles are not single-VLAN editable; only rename is supported'}))
            sys.exit(0)
        profile_entry = existing
        rename_only = True
    else:
        try:
            vlan_id = int(vlan_id)
        except (TypeError, ValueError):
            print(json.dumps({'success': False, 'error': 'Invalid VLAN ID'}))
            sys.exit(0)

        # Enforce the same 1-4094 range create_vlan does (the UI field is
        # readonly but the API must not trust the client)
        if vlan_id < 1 or vlan_id > 4094:
            print(json.dumps({'success': False, 'error': 'VLAN ID must be between 1 and 4094'}))
            sys.exit(0)

        if l2vni:
            l2vni = _v_int_range(l2vni, 1, 16777215)
            if l2vni is None:
                print(json.dumps({'success': False, 'error': 'Invalid L2VNI (must be 1-16777215)'}))
                sys.exit(0)

        # Merge onto the existing VLAN entry so schema keys the modal doesn't
        # cover (e.g. mcast_group, MLAG primary_ip/secondary_ip) survive.
        vlan_entry = existing_vlans.get(vlan_id, existing_vlans.get(str(vlan_id)))
        _had_entry = hasattr(vlan_entry, 'get')
        if not _had_entry:
            vlan_entry = {}
        # _yaml_set / _yaml_del: a key added to or taken from the end of the
        # entry leaves the comment lines that introduce the next profile
        # where they are
        def _entry_del(_key):
            # A VLAN entry is never emptied: a save can take every key away
            # (SVI off on a VLAN that has SVI keys only), and ruamel writes
            # an emptied mapping that still carries a comment as {} at column
            # 0, which no YAML parser reads back. The last key that goes
            # leaves an empty description: it is added first and so takes
            # over the comment lines that follow the entry.
            if len(vlan_entry) == 1:
                _yaml_set(vlan_entry, 'description', '')
            _yaml_del(vlan_entry, _key)

        # The description is written only when the field differs from what
        # both dialogs show for the stored value (nothing for a missing or
        # empty one): the role renders a description for every value but
        # none, so a VLAN without the key is not given an empty one, and a
        # value that stays keeps the way it is written. A box that was
        # emptied takes the key away, once the other keys are settled.
        _cur_desc = vlan_entry.get('description')
        _desc_emptied = bool(_cur_desc) and not description
        if description and description != (str(_cur_desc) if _cur_desc else ''):
            _yaml_set(vlan_entry, 'description', description)
        # An L2VNI is only written when one is submitted: a VLAN without an
        # l2vni is not stretched over EVPN and must not be given one here.
        # An empty field leaves a stored l2vni as it is; the number field of
        # the form is also empty for a value it cannot show.
        _new_vni = bool(l2vni) and str(l2vni) != str(vlan_entry.get('l2vni'))
        if _new_vni:
            _yaml_set(vlan_entry, 'l2vni', l2vni)

        # The form has fields for the IPv4 SVI keys only. A VLAN that carries
        # IPv6 SVI keys keeps all its L3 keys and the profile vrr as they are.
        _v6_keys = [k for k in ('ip6', 'even_ip6', 'odd_ip6', 'vrr_vip6', 'ipv6_nd') if k in vlan_entry]
        if _v6_keys:
            l3_lock = 'IPv6 SVI settings (' + ', '.join(_v6_keys) + ')'

        # What create-vlan refuses is refused here as well, but only for a
        # value this save changes: a VLAN that already shares an L2VNI or a
        # subnet with another one stays editable.
        _new_addrs = []
        _half_pair = None
        if svi_enabled and not l3_lock:
            _vrf_moved = str(vlan_entry.get('vrf') or 'default') != str(vrf)
            for key, val in ((('vrr_vip', vrr_vip), ('even_ip', even_ip), ('odd_ip', odd_ip)) if vrr_enabled else (('ip', gateway_ip),)):
                if val and (_vrf_moved or str(vlan_entry.get(key)) != str(val)):
                    _new_addrs.append(val)
            if vrr_enabled and any(bool(val) != bool(vlan_entry.get(key)) for key, val in (('even_ip', even_ip), ('odd_ip', odd_ip))):
                _half_pair = _vc_half_pair(even_ip, odd_ip)
        if _new_vni or _new_addrs:
            _defs = _vc_vlan_defs(vlan_config['vlan_profiles'], _all_hosts)
            _clash = _vc_vni_conflict(l2vni, vlan_id, _defs) if _new_vni else None
            if _clash:
                print(json.dumps({'success': False, 'error': _clash + '. Pick another L2VNI.'}))
                sys.exit(0)
            _clash = _server_vlan_error(_vlan_vni_owners(inventory_base), None, l2vni) if _new_vni else None
            if _clash:
                print(json.dumps({'success': False, 'error': _clash + '. Nothing was saved.'}))
                sys.exit(0)
            _clash = _vc_subnet_conflict(_new_addrs, vrf, vlan_id, _defs)
            if _clash:
                print(json.dumps({'success': False, 'error': _clash + '. Two VLANs cannot share a subnet in one VRF.'}))
                sys.exit(0)
            _clash = _vc_address_problem(*(('', vrr_vip, even_ip, odd_ip) if vrr_enabled else (gateway_ip, '', '', ''))) if _new_addrs else None
            if _clash:
                print(json.dumps({'success': False, 'error': _clash + '. Nothing was saved.'}))
                sys.exit(0)

        # A save that takes the SVI away: the box unticked, or ticked with no
        # address left (the role renders an SVI only for a VLAN that has an
        # address key). Refused while a device that carries this profile
        # still names the SVI in a DHCP entry: the entry would keep an
        # interface that no longer renders, and neither the render, the role
        # preflight nor nv-validate reports that (the end state unassign-vlan
        # refuses). A VLAN that had no SVI stays editable.
        _had_svi = any(key in vlan_entry for key in ('ip', 'vrr_vip', 'even_ip', 'odd_ip'))
        # The same question for the keys this form writes (vrf included): a
        # key the save does not change is not added to a VLAN that was an SVI
        _was_l3 = _had_svi or 'vrf' in vlan_entry
        # What the Enable VRR box of both dialogs showed for this VLAN: it is
        # ticked from the VRR addresses, not from the profile vrr.state
        _shown_vrr = any(vlan_entry.get(key) for key in ('vrr_vip', 'even_ip', 'odd_ip'))
        # The same for the Enable SVI box. A field that stays empty, or a
        # box that stays unticked, removes no key: one the dialog showed
        # nothing for (written without a value, or not an SVI address) stays
        # as it is written.
        _shown_svi = _shown_vrr or any(vlan_entry.get(key) for key in ('vrf', 'ip'))
        # A first VRR VIP on a VLAN whose box was already ticked (an even/odd
        # pair alone): the role renders the VIP only with vrr.state on
        _first_vip = bool(svi_enabled and vrr_enabled and vrr_vip) and not vlan_entry.get('vrr_vip')
        # An ip next to VRR addresses is the address of a switch that is in
        # no MLAG / EVPN-MH pair (svi_ports.j2). Both dialogs open such a
        # VLAN with the VRR fields and have no field for it: it stays while
        # the VLAN stays on VRR, and goes only when this save switches a
        # single gateway to VRR.
        _kept_ip = bool(_shown_vrr and vlan_entry.get('ip'))
        # A VIP this save changes must leave that ip in its subnet: a switch
        # outside a pair would render an SVI address and a VRR address in two
        # subnets, and neither the role preflight nor nv-validate reports
        # that. Any other change of the VRR addresses or the VRF is saved,
        # and the reply names the ip the form did not show.
        if _kept_ip and svi_enabled and vrr_enabled and not l3_lock:
            import ipaddress
            _kept_text = str(vlan_entry.get('ip')).strip()
            if vrr_vip and str(vlan_entry.get('vrr_vip')) != str(vrr_vip):
                try:
                    _fits = ipaddress.ip_interface(_kept_text).ip in ipaddress.ip_interface(str(vrr_vip).strip()).network
                except ValueError:
                    _fits = True
                if not _fits:
                    print(json.dumps({
                        'success': False,
                        'error': f'Cannot change the VRR VIP of VLAN {vlan_id} (profile {original_name}) to {vrr_vip}: '
                                 f'the VLAN also has ip {_kept_text}, the address of a switch outside an MLAG / EVPN-MH pair, '
                                 'which is not in that subnet and which this form cannot edit. '
                                 'Change the ip in inventory/group_vars/all/vlan_profiles.yaml first.'
                    }))
                    sys.exit(0)
            if _vrf_moved or any(str(vlan_entry.get(key) or '') != str(val or '')
                                 for key, val in (('vrr_vip', vrr_vip), ('even_ip', even_ip), ('odd_ip', odd_ip))):
                _kept_note = (f'VLAN {vlan_id} also has ip {_kept_text}, the address of a switch outside an MLAG / EVPN-MH pair, '
                              'which this form cannot edit; it was left unchanged. '
                              + ('' if vrr_vip or even_ip or odd_ip else 'With no VRR address left it is the only address of the SVI. ')
                              + 'Edit it in inventory/group_vars/all/vlan_profiles.yaml.')
        _keeps_svi = bool(svi_enabled and ((vrr_vip or even_ip or odd_ip or _kept_ip) if vrr_enabled else gateway_ip))
        # A relay of the VRF that the SVI leaves names an interface of another
        # one then, which the switch refuses
        _new_vrf = vrf if svi_enabled and not l3_lock and _keeps_svi and _vrf_moved else None
        # A VLAN both dialogs showed without an SVI loses nothing while the
        # box stays unticked
        if _had_svi and not l3_lock and (_new_vrf is not None or not _keeps_svi and (svi_enabled or _shown_svi)):
            # A device can also have the profile from a group_vars list
            _group_lists = _group_vlan_template_lists(inventory_base, yaml, original_name)
            _svi_users = []
            for _h, _hcfg in _all_hosts:
                _vt = _hcfg.get('vlan_templates')
                _via = None
                if not isinstance(_vt, list) or original_name not in _vt:
                    _via = _vlans_only_from_group_lists(_hcfg, vlan_config['vlan_profiles'], original_name, _group_lists).get(vlan_id)
                    if not _via:
                        continue
                _svc = _host_vlan_users(_with_inherited(inventory_base, _h, _hcfg, 'dhcp_relay', 'dhcp_relay6', 'dhcp_server'), {}, {vlan_id}, _new_vrf)[1]
                if _svc:
                    _svi_users.append({'device': _h, 'services': _svc})
                    if _via:
                        _svi_users[-1]['group_files'] = _via
            if _svi_users:
                _labels = [_u['device'] + (' (via ' + ', '.join(_u['group_files']) + ') ' if 'group_files' in _u else ' ')
                           + ', '.join(_u['services']) for _u in _svi_users]
                print(json.dumps({
                    'success': False,
                    'error': (f'Cannot move VLAN {vlan_id} (profile {original_name}) to VRF {vrf}: ' if _new_vrf is not None
                              else f'Cannot save VLAN {vlan_id} (profile {original_name}) without an SVI address: ' if svi_enabled
                              else f'Cannot turn off the SVI of VLAN {vlan_id} (profile {original_name}): ')
                             + f'interface vlan{vlan_id} is still used by ' + _ref_summary(_labels)
                             + ('. Enter an address, or take' if svi_enabled and _new_vrf is None else '. Take')
                             + ' the SVI out of the DHCP entries first.',
                    'references': _svi_users
                }))
                sys.exit(0)

        if l3_lock:
            pass
        elif svi_enabled:
            # The VRF is written when it changes and for a VLAN that becomes
            # an SVI (as create-vlan writes it): an SVI without a vrf key is in
            # the default VRF for the role and is not given the key
            if _vrf_moved or not _was_l3:
                _yaml_set(vlan_entry, 'vrf', vrf)
            # ipv6: false only when this save makes an L2-only VLAN an SVI (as
            # create-vlan writes it); the role reads an absent key as off
            if not _was_l3 and 'ipv6' not in vlan_entry:
                _yaml_set(vlan_entry, 'ipv6', False)

            # An address that stays is not written again: it keeps the way it
            # is written, and one the entry has from a merge stays there
            if vrr_enabled:
                for key, val in (('vrr_vip', vrr_vip), ('even_ip', even_ip), ('odd_ip', odd_ip), ('vrr_vmac', vrr_vmac)):
                    if val:
                        if str(vlan_entry.get(key)) != str(val):
                            _yaml_set(vlan_entry, key, val)
                    elif vlan_entry.get(key):
                        _entry_del(key)
                if 'ip' in vlan_entry and not _shown_vrr:
                    _entry_del('ip')
            else:
                if gateway_ip:
                    if str(vlan_entry.get('ip')) != str(gateway_ip):
                        _yaml_set(vlan_entry, 'ip', gateway_ip)
                elif vlan_entry.get('ip'):
                    _entry_del('ip')
                # The VRR keys go when this save switches VRR to a single
                # gateway
                if _shown_vrr:
                    for key in ('vrr_vip', 'even_ip', 'odd_ip', 'vrr_vmac'):
                        if key in vlan_entry:
                            _entry_del(key)
        elif _shown_svi:
            # SVI switched off: drop only the modal-managed L3 keys
            for key in ('vrf', 'ipv6', 'ip', 'vrr_vip', 'even_ip', 'odd_ip', 'vrr_vmac'):
                if key in vlan_entry:
                    _entry_del(key)

        if _desc_emptied:
            # An emptied box takes the key away: the role renders an empty
            # description as description: "" on the SVI. The key stays, with
            # an empty value, as the only key of the entry (see _entry_del),
            # in an anchored entry (other VLANs merge it, and ruamel 0.19
            # fails on a key that is taken from such an entry) and in an
            # entry that merges another one (the description of that one
            # would show through).
            _own = _yaml_own_keys(vlan_entry)
            if ('description' in _own and len(_own) > 1 and len(_own) == len(vlan_entry)
                    and not _yaml_anchored(vlan_entry)):
                _yaml_del(vlan_entry, 'description')
            else:
                _yaml_set(vlan_entry, 'description', '')

        # Update this VLAN in the profile's existing vlans (preserve other VLANs)
        if not vlan_entry and not _had_entry:
            # A VLAN that is written without a value and gets no key stays so
            pass
        elif vlan_id not in existing_vlans and str(vlan_id) in existing_vlans:
            existing_vlans[str(vlan_id)] = vlan_entry
        else:
            existing_vlans[vlan_id] = vlan_entry

        # Merge at profile level too (preserve keys other than vrr/vlans)
        profile_entry = existing
        vrr_cfg = profile_entry.get('vrr')
        if l3_lock:
            pass
        else:
            # Written only when this save changes it: the box is not as the
            # dialog showed it, or the VLAN gets its first VRR VIP. The role
            # reads an absent vrr (or state) as off and yes/on as on. A
            # profile that keeps VRR addresses while its state is off opens
            # with the box ticked; saving it as shown must not switch VRR on.
            _want_vrr = bool(vrr_enabled) if svi_enabled else False
            _cur_vrr = vrr_cfg.get('state') if hasattr(vrr_cfg, 'get') else None
            _cur_on = _cur_vrr is True or (isinstance(_cur_vrr, str) and _cur_vrr.strip().lower() in ('true', 'yes', 'on'))
            if (_want_vrr != _shown_vrr or _first_vip) and _cur_on != _want_vrr:
                if hasattr(vrr_cfg, 'get'):
                    vrr_cfg['state'] = _want_vrr
                else:
                    _yaml_set(profile_entry, 'vrr', {'state': _want_vrr})
        profile_entry['vlans'] = existing_vlans

        # What assign-vlans refuses for a device is refused here for every device
        # that has the profile: a VRF it does not define, or no address for its
        # side of a pair. One that could not take it before does not hold it up.
        if svi_enabled and not l3_lock:
            _then = dict(vlan_config['vlan_profiles'].items())
            _then[original_name] = _stored_profile

            def _new_problems(_h, _hcfg, _names):
                _alone = dict(_hcfg.items(), vlan_templates=[_t for _t in _names if _t != original_name])
                _groups = _inherited_vars(inventory_base, _h)
                return [] if _vc_assign_problems(_h, _alone, [original_name], _then, _groups) else _vc_assign_problems(
                    _h, _alone, [original_name], vlan_config['vlan_profiles'], _groups)

            _refused = [_p for _h, _hcfg in _users for _p in _new_problems(_h, _hcfg, _templates(_h, _hcfg))]
            if _refused:
                print(json.dumps({'success': False, 'error': 'Nothing was saved. ' + _ref_summary(_refused, 3)}))
                sys.exit(0)
            if _half_pair:
                print(json.dumps({'success': False, 'error': _half_pair + '. Nothing was saved.'}))
                sys.exit(0)
            # A device without a list of its own can have the profile from that of a
            # group. Where its groups cannot be told, this is only said
            _unsure = [(_h, _hcfg) for _h, _hcfg in _all_hosts
                       if 'vlan_templates' not in _hcfg and not _inherited_vars(inventory_base, _h).get('vlan_templates', (None, '', True))[2]]
            for _gf, _names in _group_vlan_template_lists(inventory_base, yaml, original_name) if _unsure else ():
                _problems = [_p for _h, _hcfg in _unsure for _p in _new_problems(_h, _hcfg, _names)]
                if _problems:
                    _kept_note = ' '.join(filter(None, (_kept_note, f'{_gf} gives this VLAN to its group. If the device is in it: ' + _ref_summary(_problems, 3) + '.')))

    # A renamed profile keeps its place in the file: the comment lines that
    # follow it introduce the profile after it, and the comment that ends
    # its key line stays on that line
    if is_rename:
        _refuse_unwritable(inventory_base, _vlan_template_files(inventory_base, yaml, original_name), original_name)
        _profiles = vlan_config['vlan_profiles']
        try:
            _pos = _yaml_own_keys(_profiles).index(original_name)
            _key_note = _profiles.ca.items.pop(original_name, None)
            del _profiles[original_name]
            _profiles.insert(_pos, profile_name, profile_entry)
            if _key_note is not None:
                _profiles.ca.items[profile_name] = _key_note
        except Exception:
            _profiles.pop(original_name, None)
            _profiles[profile_name] = profile_entry
    else:
        vlan_config['vlan_profiles'][profile_name] = profile_entry

    # Save
    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(vlan_profiles_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, vlan_profiles_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            yaml.dump(vlan_config, _tmp_f)
        shutil.move(_tmp_path, vlan_profiles_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise

    # On rename, rewrite vlan_templates references (old -> new) in every
    # inventory var file (host_vars *.yaml/*.yml + group_vars)
    updated_hosts = []
    update_errors = {}
    if is_rename:
        host_vars_dir = os.path.join(inventory_base, 'host_vars')
        for hv in _iter_inventory_var_files(inventory_base, _exclude=(vlan_profiles_file,)):
            try:
                hv_cfg = _load_if_named(yaml, hv, original_name)
            except OSError:
                continue    # _not_written_note names it
            except Exception as _we:
                update_errors[os.path.relpath(hv, inventory_base)] = _why_not_read(_we)
                continue
            if not hasattr(hv_cfg, 'get'):
                continue
            templates = hv_cfg.get('vlan_templates')
            if not isinstance(templates, list):
                continue
            changed = False
            for i, t in enumerate(templates):
                if t == original_name:
                    templates[i] = profile_name
                    changed = True
            if changed:
                _hpath = ''
                try:
                    _hfd, _hpath = tempfile.mkstemp(dir=os.path.dirname(hv), suffix='.tmp')
                    _nfa_mode_floor(_hfd, hv)
                    with os.fdopen(_hfd, 'w') as _hf:
                        yaml.dump(hv_cfg, _hf)
                    shutil.move(_hpath, hv)
                    if os.path.dirname(hv) == host_vars_dir:
                        updated_hosts.append(os.path.basename(hv).rsplit('.', 1)[0])
                    else:
                        updated_hosts.append(os.path.relpath(hv, inventory_base))
                except Exception as _we:
                    if os.path.exists(_hpath): os.unlink(_hpath)
                    update_errors[os.path.relpath(hv, inventory_base)] = str(_we)

    _resp = {
        'success': True,
        'profile_name': profile_name,
        'renamed': is_rename,
        'updated_hosts': updated_hosts,
        'devices': list(dict.fromkeys(_h for _h, _hcfg in _users))
    }
    if update_errors:
        _resp['update_errors'] = update_errors
    if _kept_note:
        _resp['warning'] = _kept_note
    if l3_lock:
        _resp['warning'] = (f'VLAN {vlan_id} has {l3_lock} that this form cannot edit; '
                            'its SVI, VRF and VRR settings were left unchanged. '
                            'Edit them in inventory/group_vars/all/vlan_profiles.yaml.')
    if rename_only:
        # The forms echo the first VLAN of such a profile, so an edit of the
        # other fields cannot be told from that echo: say what was saved
        _resp['rename_only'] = True
        _resp['warning'] = (f'Only the profile name was changed. {profile_name} holds {len(existing_vlans)} VLANs; '
                            'their description, L2VNI and SVI settings cannot be edited in this form and were left unchanged. '
                            'Edit them in inventory/group_vars/all/vlan_profiles.yaml.')
    _note = _not_written_note(inventory_base, update_errors, original_name) if is_rename else ''
    if _note:
        _resp['warning'] = ' '.join(filter(None, (_resp.get('warning'), _note)))
    print(json.dumps(_resp))

except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
}

# Bulk re-assignment of sw_port_profile across devices (Fabric Migration page).
# POST JSON: {plan_name, dry_run, changes: {device: {interfaces: {port: {old, new}},
# bonds: {bond: {old, new}}}}}. Every 'new' profile must exist in
# sw_port_profiles.yaml; a port whose current profile differs from 'old' is
# skipped (drift protection), never overwritten blindly. Applied changes are
# recorded as a plan JSON under $ANSIBLE_DIR/.migrations for audit/rollback.
migrate_port_profiles() {
    acquire_lock
    read_post_body 10485760
    # Bulk plans can exceed execve's per-env-string limit (~128 KB, E2BIG);
    # hand the body to python via a temp file instead of the environment.
    POST_DATA_FILE=$(mktemp /tmp/fabric-migrate.XXXXXX) || {
        echo '{"success": false, "error": "Cannot create temp file"}'
        return
    }
    printf '%s' "$POST_DATA" > "$POST_DATA_FILE"
    unset POST_DATA
    export POST_DATA_FILE

    python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
import io
import json
import os
import re
import sys
import tempfile
import shutil
from datetime import datetime
from ruamel.yaml import YAML

yaml = YAML()
yaml.preserve_quotes = True
# Emit sequences in the hand-maintained inventory house style ("  - item").
# NOTE: the other host_vars writers in this file still use ruamel defaults
# (dash at parent column); files edited by both endpoints will alternate
# list-indent styles until those writers adopt the same setting.
yaml.indent(mapping=2, sequence=4, offset=2)
_nfa_yaml11_guard(yaml)
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_transactions import yaml11_reference
except ModuleNotFoundError:
    from nfa.fabric_transactions import yaml11_reference

NAME_RE = re.compile(r'^[A-Za-z0-9_.-]+$')


def fail(msg):
    print(json.dumps({'success': False, 'error': msg}))
    sys.exit(0)


try:
    with open(os.environ.get('POST_DATA_FILE') or '/dev/null') as _pf:
        data = json.loads(_pf.read() or '{}')
except Exception:
    fail('Invalid JSON payload')

changes = data.get('changes')
dry_run = bool(data.get('dry_run'))
plan_name = re.sub(r'[^A-Za-z0-9_-]', '-', str(data.get('plan_name') or 'migration'))[:64] or 'migration'

if not isinstance(changes, dict) or not changes:
    fail('No changes provided')

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
inventory_base = os.path.join(ansible_dir, 'inventory')

# Validate names and collect target profiles before touching any file
targets = set()
for device, sections in changes.items():
    if not NAME_RE.match(str(device)):
        fail(f'Invalid device name: {device}')
    if not isinstance(sections, dict):
        fail(f'Invalid changes for device {device}')
    for section in ('interfaces', 'bonds'):
        ports = sections.get(section) or {}
        if not isinstance(ports, dict):
            fail(f'Invalid {section} for device {device}')
        for port, mv in ports.items():
            if not NAME_RE.match(str(port)):
                fail(f'Invalid port name: {port}')
            if not isinstance(mv, dict):
                fail(f'Invalid change entry for {device}/{port}')
            new = mv.get('new')
            old = mv.get('old')
            # new == ''/null removes sw_port_profile (assignment rollback)
            if new is None:
                new = ''
                mv['new'] = ''
            if new != '' and (not isinstance(new, str) or not NAME_RE.match(new)):
                fail(f'Invalid target profile for {device}/{port}')
            # old '' = "expect no profile" guard for first-time assignments
            if old is not None and old != '' and (not isinstance(old, str) or not NAME_RE.match(old)):
                fail(f'Invalid source profile for {device}/{port}')
            if new:
                targets.add(new)

# Every target profile must exist (prevents dangling sw_port_profile refs)
spp_file = os.path.join(inventory_base, 'group_vars', 'all', 'sw_port_profiles.yaml')
try:
    with open(spp_file, 'r') as f:
        spp = yaml.load(f) or {}
except Exception as e:
    fail(f'Cannot read sw_port_profiles.yaml: {e}')
if not hasattr(spp, 'get'):
    fail('sw_port_profiles.yaml top level is not a mapping')
profiles = spp.get('sw_port_profiles') or {}
missing = sorted(t for t in targets if t not in profiles)
if missing:
    fail('Target profiles not found in sw_port_profiles.yaml: ' + ', '.join(missing))

# A fabric port (BGP unnumbered peer, MLAG peerlink member) never takes a
# profile: the role would render it as a bridge port and keep the neighbor.
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from migration_bounce import fabric_ports, load_bgp_profiles, shadowing_host_vars, with_group_vrfs
except ModuleNotFoundError:
    from nfa.migration_bounce import fabric_ports, load_bgp_profiles, shadowing_host_vars, with_group_vrfs
try:
    bgp_profiles = load_bgp_profiles(ansible_dir)
except Exception as e:
    fail(f'Cannot read bgp_profiles.yaml: {e}')

writes = []
results = {}
plan_changes = {}
total_applied = 0
total_skipped = 0

# Some config generators emit '#    sw_port_profile: DEFINE_IT'
# placeholders on unassigned ports; once the real key is written the stale
# comment next to it would read as a duplicate. Scrub exactly those comment
# lines, best-effort: comment plumbing varies across ruamel token layouts,
# and a survivor comment is cosmetic, never wrong YAML.
PLACEHOLDER_COMMENT_RE = re.compile(r'#\s*sw_port_profile\s*:')


def drop_placeholder_comments(entry, ports, port):
    # Those behind the port that got the profile; the lines of the others stay.
    # The lines behind an empty port ({}) are kept with the port after it.
    after = list(ports)[list(ports).index(port) + 1:][:1]
    for node, keys, slots in ((entry, None, range(4)), (ports, [port], (0, 2, 3)), (ports, after, (1,))):
        try:
            items = node.ca.items
        except AttributeError:
            continue
        try:
            for key in list(items) if keys is None else keys:
                toks = items.get(key) or []
                changed = False
                for i, tok in enumerate(toks):
                    if i not in slots:
                        continue
                    group = tok if isinstance(tok, list) else [tok]
                    for j, t in enumerate(group):
                        val = getattr(t, 'value', None)
                        if not val or not PLACEHOLDER_COMMENT_RE.search(val):
                            continue
                        kept = '\n'.join(l for l in val.split('\n')
                                         if not PLACEHOLDER_COMMENT_RE.search(l))
                        if kept.strip():
                            t.value = kept if kept.endswith('\n') or not val.endswith('\n') else kept + '\n'
                        else:
                            group[j] = None
                        changed = True
                    if isinstance(tok, list):
                        toks[i] = [t for t in group if t is not None] or None
                    else:
                        toks[i] = group[0]
                if changed and not any(t for t in toks if t):
                    del items[key]
        except Exception:
            pass  # cosmetic cleanup only; never block the migration


def other_use(section, port, entry, cfg):
    # Load Ports does not offer such a port, but it may have become one since
    if entry.get('ip') or entry.get('vrf'):
        return 'it is a routed port'
    if section != 'interfaces':
        return None
    if entry.get('subinterfaces'):
        return 'it carries sub-interfaces'
    if entry.get('breakout') and not str(entry['breakout']).startswith('1x'):
        return 'it is broken out'
    bonds = cfg.get('bonds')
    for name, bond in (bonds.items() if hasattr(bonds, 'items') else ()):
        if hasattr(bond, 'get') and port in [str(m) for m in bond.get('bond_members') or bond.get('members') or []]:
            return f'it is a member of {name}'
    return None


def skip_all(sections, reason):
    # A device that cannot be edited skips every requested port, so the
    # totals account for each port that was not written.
    return [{'section': section, 'name': port, 'reason': reason}
            for section in ('interfaces', 'bonds')
            for port in (sections.get(section) or {})]


for device, sections in changes.items():
    hv_file = os.path.join(inventory_base, 'host_vars', device + '.yaml')
    alt = os.path.join(inventory_base, 'host_vars', device + '.yml')
    shadow = shadowing_host_vars(ansible_dir, device)
    if shadow and (os.path.exists(hv_file) or os.path.exists(alt)):
        # Ansible stops at host_vars/<host> (a directory or a file without an
        # extension) and never loads the file that would be written here: the
        # device is refused for the same reason as with the two files below.
        edited = os.path.basename(hv_file if os.path.exists(hv_file) else alt)
        skipped = skip_all(sections, f'two host_vars sources ({shadow} and {edited})')
        total_skipped += len(skipped)
        results[device] = {'applied': 0, 'skipped': skipped, 'error': (
            f'{device} has {shadow} next to {edited}. '
            f'Ansible loads only {shadow}, so a change written to {edited} '
            'would not reach the generated config. Nothing was written for this device. '
            'Merge them into one and delete the other.')}
        continue
    if os.path.exists(hv_file) and os.path.exists(alt):
        # Ansible loads only <host>.yml. A profile written to <host>.yaml would
        # be reported as applied, deployed and bounced without ever reaching
        # the generated config, so the device is refused as a whole.
        skipped = skip_all(sections, 'two host_vars files (.yaml and .yml)')
        total_skipped += len(skipped)
        results[device] = {'applied': 0, 'skipped': skipped, 'error': (
            f'{device} has two host_vars files: {device}.yaml and {device}.yml. '
            f'Ansible loads only {device}.yml, so a change written to {device}.yaml '
            'would not reach the generated config. Nothing was written for this device. '
            'Merge them into one file and delete the other.')}
        continue
    if not os.path.exists(hv_file) and os.path.exists(alt):
        hv_file = alt
    if not os.path.exists(hv_file):
        skipped = skip_all(sections, 'host_vars file not found')
        total_skipped += len(skipped)
        results[device] = {'applied': 0, 'skipped': skipped, 'error': 'host_vars file not found'}
        continue

    try:
        with open(hv_file, 'r') as f:
            cfg = yaml.load(f) or {}
    except Exception as e:
        skipped = skip_all(sections, 'host_vars could not be parsed')
        total_skipped += len(skipped)
        results[device] = {'applied': 0, 'skipped': skipped, 'error': f'Cannot parse host_vars: {e}'}
        continue
    if not hasattr(cfg, 'get'):
        skipped = skip_all(sections, 'host_vars top level is not a mapping')
        total_skipped += len(skipped)
        results[device] = {'applied': 0, 'skipped': skipped, 'error': 'host_vars top level is not a mapping'}
        continue

    # A host without host-level vrfs takes them from its group, as get-device
    # shows it: the uplinks of such a host are fabric ports too.
    try:
        fabric = fabric_ports(with_group_vrfs(ansible_dir, device, cfg), bgp_profiles)
    except Exception as e:
        skipped = skip_all(sections, 'group_vars vrfs could not be parsed')
        total_skipped += len(skipped)
        results[device] = {'applied': 0, 'skipped': skipped,
                           'error': f'Cannot parse the group_vars vrfs of {device}: {e}'}
        continue

    applied = []
    skipped = []
    for section in ('interfaces', 'bonds'):
        wanted = sections.get(section) or {}
        node = cfg.get(section) or {}
        for port, mv in wanted.items():
            new = mv['new']
            old = mv.get('old')
            entry = node.get(port) if hasattr(node, 'get') else None
            if not hasattr(entry, 'get'):
                skipped.append({'section': section, 'name': port, 'reason': 'not found in host_vars'})
                continue
            # Removal stays allowed: it is the way to undo a profile that an
            # earlier plan put on such a port.
            if new and port in fabric:
                skipped.append({'section': section, 'name': port,
                                'reason': f'{fabric[port]}: fabric ports cannot carry a sw_port_profile'})
                continue
            current = entry.get('sw_port_profile')
            # old '' = expect NO profile (first-time assignment drift guard);
            # old None = no check (explicit escape hatch)
            if old is not None and (current or '') != old:
                skipped.append({'section': section, 'name': port,
                                'reason': f'current profile is {current or "(none)"}, expected {old or "(none)"}'})
                continue
            use = other_use(section, port, entry, cfg) if new and not current else None
            if use:
                skipped.append({'section': section, 'name': port, 'reason': f'{use} now, and takes no profile. Load the ports again'})
                continue
            if not new:
                if current is None:
                    skipped.append({'section': section, 'name': port, 'reason': 'no profile to remove'})
                    continue
                if not dry_run:
                    _yaml_del(_yaml_own_copy(cfg, node, port), 'sw_port_profile')
                applied.append({'section': section, 'name': port, 'old': current, 'new': None})
                continue
            if current == new:
                skipped.append({'section': section, 'name': port, 'reason': 'already on target profile'})
                continue
            if not dry_run:
                # Written the way sw_port_profiles.yaml keys the profile
                entry = _yaml_own_copy(cfg, node, port)
                _yaml_set(entry, 'sw_port_profile', yaml11_reference(yaml, spp_file, 'sw_port_profiles', new))
                if current is None:
                    drop_placeholder_comments(entry, node, port)
            applied.append({'section': section, 'name': port, 'old': current, 'new': new})

    if applied and not dry_run:
        try:
            stream = io.StringIO()
            yaml.dump(cfg, stream)
            writes.append((stream.getvalue().encode('utf-8'), hv_file))
        except Exception as e:
            fail(f'Cannot serialize {device}: {e}')

    total_applied += len(applied)
    total_skipped += len(skipped)
    results[device] = {'applied': len(applied), 'skipped': skipped}
    plan_changes[device] = {'applied': applied, 'skipped': skipped}

plan_id = None
if total_applied and not dry_run:
    plans_dir = os.path.join(ansible_dir, '.migrations')
    try:
        os.makedirs(plans_dir, exist_ok=True)
        plan_id = datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '_' + plan_name
        plan_record = {
            'id': plan_id,
            'name': plan_name,
            'created': datetime.now().astimezone().isoformat(timespec='seconds'),
            'total_applied': total_applied,
            'total_skipped': total_skipped,
            'changes': plan_changes,
        }
        writes.append((json.dumps(plan_record, indent=2).encode('utf-8'),
                       os.path.join(plans_dir, plan_id + '.json')))
        sys.path.insert(0, os.environ.get('NFA_DIR', ''))
        try:
            from fabric_transactions import atomic_write_bytes
        except ModuleNotFoundError:
            from nfa.fabric_transactions import atomic_write_bytes
        atomic_write_bytes(writes, ansible_dir)
    except Exception as exc:
        fail(f'Migration was not committed: {exc}')

print(json.dumps({
    'success': True,
    'dry_run': dry_run,
    'plan_id': plan_id,
    'results': results,
    'total_applied': total_applied,
    'total_skipped': total_skipped,
}))
PYTHON
    rm -f "$POST_DATA_FILE"
}

list_migration_plans() {
    python3 << 'PYTHON'
import json
import os

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
plans_dir = os.path.join(ansible_dir, '.migrations')
plans = []
if os.path.isdir(plans_dir):
    for fn in sorted(os.listdir(plans_dir), reverse=True):
        # selection-patterns.json shares this directory but is not a plan
        if not fn.endswith('.json') or fn == 'selection-patterns.json':
            continue
        try:
            with open(os.path.join(plans_dir, fn), 'r') as f:
                p = json.load(f)
            if not isinstance(p, dict) or 'changes' not in p:
                continue
            plans.append({
                'id': p.get('id') or fn[:-5],
                'name': p.get('name'),
                'created': p.get('created'),
                # Same rule as the page (planDevices): a device counts when
                # at least one of its ports was applied
                'devices': sorted(d for d, rec in (p.get('changes') or {}).items()
                                  if isinstance(rec, dict) and rec.get('applied')),
                'total_applied': p.get('total_applied', 0),
            })
        except Exception:
            continue
print(json.dumps({'success': True, 'plans': plans}))
PYTHON
}

get_migration_plan() {
    local plan_id
    plan_id=$(echo "$QUERY_STRING" | grep -oP 'plan=\K[^&]*' | head -1)
    export PLAN_ID="$plan_id"
    python3 << 'PYTHON'
import json
import os
import re

plan_id = os.environ.get('PLAN_ID', '')
if not re.match(r'^[A-Za-z0-9_-]+$', plan_id) or plan_id == 'selection-patterns':
    print(json.dumps({'success': False, 'error': 'Invalid plan id'}))
    raise SystemExit(0)
ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
plan_file = os.path.join(ansible_dir, '.migrations', plan_id + '.json')
if not os.path.exists(plan_file):
    print(json.dumps({'success': False, 'error': 'Plan not found'}))
    raise SystemExit(0)
try:
    with open(plan_file, 'r') as f:
        plan = json.load(f)
    print(json.dumps({'success': True, 'plan': plan}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
}

# Shared selection patterns for the Fabric Migration wizard. Stored next to
# the migration plans so they are per-project (per ANSIBLE_DIR) and shared
# across operators, instead of the old per-browser localStorage copy.
get_selection_patterns() {
    python3 << 'PYTHON'
import json
import os

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
path = os.path.join(ansible_dir, '.migrations', 'selection-patterns.json')
patterns = None
try:
    with open(path) as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get('patterns')
    if isinstance(data, list):
        patterns = [str(p) for p in data if isinstance(p, str) and p.strip()]
except (OSError, ValueError):
    pass
print(json.dumps({'success': True, 'patterns': patterns}))
PYTHON
}

save_selection_patterns() {
    acquire_lock
    read_post_body
    CURRENT_PATTERNS=$(get_selection_patterns)
    export POST_DATA CURRENT_PATTERNS
    python3 << 'PYTHON'
import json
import os
import shutil
import sys
import tempfile


def fail(msg):
    print(json.dumps({'success': False, 'error': msg}))
    sys.exit(0)


try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except ValueError:
    fail('Invalid JSON payload')

patterns = data.get('patterns')
if not isinstance(patterns, list):
    fail('patterns must be a list')
clean = []
for p in patterns:
    if not isinstance(p, str):
        fail('patterns must be strings')
    p = p.strip()
    if not p:
        continue
    if len(p) > 300:
        fail('pattern too long (max 300 chars)')
    clean.append(p)
if len(clean) > 100:
    fail('too many patterns (max 100)')
# What the page had loaded: of two who add a line, the second took the first one's away
current = json.loads(os.environ['CURRENT_PATTERNS'])['patterns'] or None
if 'expected' in data and (data['expected'] or None) != current:
    print(json.dumps({'success': False, 'conflict': True, 'patterns': current,
                      'error': 'the patterns were changed since this page loaded them'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
mig_dir = os.path.join(ansible_dir, '.migrations')
path = os.path.join(mig_dir, 'selection-patterns.json')
try:
    if not clean:
        # Empty list = reset to built-in defaults
        if os.path.exists(path):
            os.unlink(path)
        print(json.dumps({'success': True, 'patterns': None}))
        sys.exit(0)
    os.makedirs(mig_dir, exist_ok=True)
    _fd, _path = tempfile.mkstemp(dir=mig_dir, suffix='.tmp')
    os.fchmod(_fd, 0o644)  # mkstemp defaults to 0600
    with os.fdopen(_fd, 'w') as f:
        json.dump({'patterns': clean}, f, indent=2)
    shutil.move(_path, path)
except OSError as e:
    fail(f'Cannot write patterns: {e}')
print(json.dumps({'success': True, 'patterns': clean}))
PYTHON
}

# Port -> design-metadata join for the Fabric Migration facet filters.
# Reads the published active P2P design (active-p2p.json, uploaded via the
# Ask-AI design flow) and returns per-device port entries carrying
# rack / RU / SU / peer straight from the cabling workbook, so ports can be
# grouped by physical location instead of description regexes. Best-effort:
# devices without design rows simply return empty lists.
get_p2p_enrichment() {
    read_post_body
    export POST_DATA
    WEB_ROOT_DIR=$(cd "$(dirname "$0")" && pwd)
    export WEB_ROOT_DIR
    python3 << 'PYTHON'
import json
import os
import re
import sys


def fail(msg, **extra):
    out = {'success': False, 'error': msg}
    out.update(extra)
    print(json.dumps(out))
    sys.exit(0)


try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except ValueError:
    fail('Invalid JSON payload')

devices = data.get('devices')
if not isinstance(devices, list) or not devices:
    fail('No devices provided')
if len(devices) > 500:
    fail('Too many devices')
NAME_RE = re.compile(r'^[A-Za-z0-9_.-]+$')
devices = [str(d) for d in devices]
for d in devices:
    if not NAME_RE.match(d):
        fail(f'Invalid device name: {d}')

web_root = os.environ.get('WEB_ROOT_DIR', '')
if web_root and web_root not in sys.path:
    sys.path.insert(0, web_root)
try:
    import ai_p2p
except Exception as e:
    fail(f'P2P module unavailable: {e}')

nfa_dir = ''
try:
    with open('/etc/nfa.conf') as f:
        for line in f:
            if line.startswith('NFA_DIR='):
                nfa_dir = line.split('=', 1)[1].replace('\t', ' ').split(' #')[0].strip().strip('"\'')     # without a comment behind it
                break
except OSError:
    pass
nfa_dir = nfa_dir or '/home/nfa/nfa'

design_path = None
for base in (os.path.join(nfa_dir, 'monitor-results'),
             os.path.join(web_root, 'monitor-results')):
    p = os.path.join(base, 'active-p2p.json')
    if os.path.isfile(p):
        design_path = p
        break
if not design_path:
    fail('no active P2P design uploaded', no_design=True)

try:
    conns = ai_p2p.load_connections(design_path)
except Exception as e:
    fail(f'active P2P design could not be read: {e}')

# Device aliases (design name <-> live name), both directions, same file the
# Ask-AI lookups use.
alias_fwd = {}
alias_rev = {}
try:
    with open(os.path.join(web_root, 'display-aliases.json')) as fh:
        _al = (json.load(fh) or {}).get('devices') or {}
    for k, v in _al.items():
        if k and v:
            alias_fwd[str(k).strip().lower()] = str(v).strip()
            alias_rev[str(v).strip().lower()] = str(k).strip()
except Exception:
    pass

# One pass over the design: device_key -> [(side, peer_side, record)]
index = {}
for record in ai_p2p._records_of(conns):
    for side, peer in (('source', 'dest'), ('dest', 'source')):
        name = record.get(side + '_name', '')
        if not name:
            continue
        for k in ai_p2p._device_keys(name):
            index.setdefault(k, []).append((side, peer, record))

# Three-part design ports take their breakout width from the interfaces the
# switches reported in the last LLDP run, looked up under the design label
# too. A missing, unreadable or stale neighbour file gives None: the design
# alone then decides, as before.
try:
    live_ports = ai_p2p.load_live_ports(
        os.path.join(nfa_dir, 'lldp-results', 'lldp_neighbors.json'), alias_rev)
except Exception:
    live_ports = None
resolved = ai_p2p.resolve_port_map(conns, live_ports)
SU_RE = re.compile(r'\bSU\s*[-_]?(\d+)', re.IGNORECASE)

out = {}
for dev in devices:
    low = dev.strip().lower()
    candidates = {low}
    for alt in (alias_fwd.get(low), alias_rev.get(low)):
        if alt:
            candidates.add(alt.strip().lower())
    entries = []
    seen = set()
    for cand in candidates:
        for side, peer, record in index.get(cand, []):
            port = record.get(side + '_port', '')
            os_port = ai_p2p.resolved_os_port(resolved, record.get(side + '_name', ''), port)
            # Dedup by the group-fitted OS lane when resolved: _port_key alone
            # collapses distinct X/Y/Z lanes (1/1/1 and 1/2/1 both -> '1/1').
            key = os_port or ai_p2p._port_key(port)
            if key in seen:
                continue
            seen.add(key)
            if os_port:
                # Three-part X/Y/Z ports: _port_aliases would emit every
                # candidate breakout lane; the group-fitted resolution is
                # authoritative, so ship only the exact spelling + os port.
                p_clean = str(port).strip().lower().replace(' ', '')
                aliases = sorted({p_clean, os_port})
            else:
                aliases = sorted(ai_p2p._port_aliases(port))
            sheet = record.get('sheet_name', '') or ''
            m = SU_RE.search(sheet)
            entries.append({
                'port': port,
                'os_port': os_port,
                'aliases': aliases,
                'rack': record.get(side + '_rack', ''),
                'ru': record.get(side + '_ru', ''),
                'peer': record.get(peer + '_name', ''),
                'peer_port': record.get(peer + '_port', ''),
                'peer_rack': record.get(peer + '_rack', ''),
                'peer_ru': record.get(peer + '_ru', ''),
                'su': m.group(1) if m else '',
                'sheet': sheet,
            })
    out[dev] = entries

print(json.dumps({'success': True, 'devices': out,
                  'design': os.path.basename(design_path)}))
PYTHON
}

# Per-device live-state table (ARP/MAC/routes per VRF) collected by
# fabric-scan.sh into $NFA_DIR/monitor-results/fabric-tables — that tree is
# not under WEB_ROOT, so the Fabric Migration verify step reads it through
# this action instead of a static fetch.
get_fabric_table() {
    export DEVICE_HOSTNAME="$HOSTNAME"
    python3 << 'PYTHON'
import json
import os
import re

hostname = os.environ.get('DEVICE_HOSTNAME', '')
if not re.match(r'^[A-Za-z0-9_.-]+$', hostname or ''):
    print(json.dumps({'success': False, 'error': 'Invalid hostname'}))
    raise SystemExit(0)

nfa_dir = ''
try:
    with open('/etc/nfa.conf') as f:
        for line in f:
            if line.startswith('NFA_DIR='):
                nfa_dir = line.split('=', 1)[1].replace('\t', ' ').split(' #')[0].strip().strip('"\'')     # without a comment behind it
                break
except OSError:
    pass
nfa_dir = nfa_dir or '/home/nfa/nfa'

path = os.path.join(nfa_dir, 'monitor-results', 'fabric-tables', hostname + '.json')
try:
    with open(path) as f:
        print(json.dumps({'success': True, 'table': json.load(f)}))
except (OSError, ValueError):
    print(json.dumps({'success': False, 'error': 'fabric-tables not available'}))
PYTHON
}

# Main handler
parse_query

case "$ACTION" in
    "list-devices")
        list_devices
        ;;
    "get-device")
        get_device "$HOSTNAME"
        ;;
    "get-inherited")
        get_inherited "$HOSTNAME"
        ;;
    "get-vlan-profiles")
        get_vlan_profiles
        ;;
    "get-vlan-report")
        get_vlan_report
        ;;
    "get-port-profiles")
        get_port_profiles
        ;;
    "get-fabric-port-state")
        get_fabric_port_state
        ;;
    "create-port-profile")
        create_port_profile
        ;;
    "update-port-profile")
        update_port_profile
        ;;
    "delete-port-profile")
        delete_port_profile
        ;;
    "migrate-port-profiles")
        migrate_port_profiles
        ;;
    "list-migration-plans")
        list_migration_plans
        ;;
    "get-migration-plan")
        get_migration_plan
        ;;
    "get-fabric-table")
        get_fabric_table
        ;;
    "get-selection-patterns")
        get_selection_patterns
        ;;
    "save-selection-patterns")
        save_selection_patterns
        ;;
    "get-p2p-enrichment")
        get_p2p_enrichment
        ;;
    "get-bgp-profiles")
        get_bgp_profiles
        ;;
    "create-bgp-profile")
        create_bgp_profile
        ;;
    "update-bgp-profile")
        update_bgp_profile
        ;;
    "delete-bgp-profile")
        delete_bgp_profile
        ;;
    "get-vrfs")
        get_vrfs
        ;;
    "create-vlan")
        create_vlan
        ;;
    "delete-vlan")
        delete_vlan
        ;;
    "assign-vlans")
        assign_vlans
        ;;
    "unassign-vlan")
        unassign_vlan
        ;;
    "update-vlan")
        update_vlan
        ;;
    "bulk-create-vlans")
        bulk_create_vlans
        ;;
    "get-available-vrfs")
        get_available_vrfs
        ;;
    "get-leaking-vrfs")
        get_leaking_vrfs
        ;;
    "create-vrf")
        create_vrf
        ;;
    "create-vrf-bulk")
        create_vrf_bulk
        ;;
    "assign-vrfs")
        assign_vrfs
        ;;
    "unassign-vrf")
        unassign_vrf
        ;;
    "delete-vrf-global")
        delete_vrf_global
        ;;
    "get-vrf-report")
        get_vrf_report
        ;;
    "get-all-leaked-subnets")
        # Get all leaked subnets with their target VRFs
        python3 << PYTHON
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import yaml  # PyYAML - faster for read-only operations
import os
import glob

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = f"{ansible_dir}/inventory/host_vars"
bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"

try:
    bgp_data = _load_inventory_yaml(bgp_file)
    
    profiles = bgp_data.get('bgp_profiles', {})
    route_map_to_target = {}
    route_map_to_targets = {}  # route_map -> every VRF that imports through it
    route_map_sources = {}  # route_map -> {such a VRF: the VRFs it imports from}
    leaked_subnets = {}
    leaking_hosts = {}  # prefix-list -> {subnet: the devices whose list has it}, for the second pass
    route_map_hosts = {}  # route_map -> the devices with a VRF that imports through it
    unknown_hosts = set()  # the devices whose prefix-lists cannot be told here
    
    # Single pass: collect both route_map mapping AND prefix_lists
    # (host_vars may use either extension; .yaml wins when both exist)
    _seen_hosts = set()
    _files = glob.glob(f"{host_vars_dir}/*.yaml") + glob.glob(f"{host_vars_dir}/*.yml")
    # A device can also have a folder, or everything from its groups
    _others = _other_devices(f"{ansible_dir}/inventory", [os.path.splitext(os.path.basename(_f))[0] for _f in _files])
    for yaml_file, _own in [(_f, None) for _f in _files] + _others:
        _stem = yaml_file if _own is not None else os.path.splitext(os.path.basename(yaml_file))[0]
        if _stem in _seen_hosts:
            continue
        _seen_hosts.add(_stem)
        try:
            device_data = _load_inventory_yaml(yaml_file) if _own is None else _own
            # With what the device has from its groups; its own variables go before those
            _from_groups = _inherited_vars(f"{ansible_dir}/inventory", _stem)
            if any(_key not in (device_data or {}) and not _from_groups.get(_key, (None, '', True))[2] for _key in ('common_policies', 'policies')):
                unknown_hosts.add(_stem)
            device_data = {**{_key: _value for _key, (_value, _file, _sure) in _from_groups.items() if _sure}, **(device_data or {})}
            
            # Collect route_map -> target_vrf mapping from VRFs
            vrfs = device_data.get('vrfs') or {}
            for vrf_name, vrf_config in vrfs.items():
                if isinstance(vrf_config, dict):
                    bgp = vrf_config.get('bgp', {})
                    bgp_profile = bgp.get('bgp_profile', '')
                    if bgp_profile in profiles:
                        profile = profiles[bgp_profile]
                        ipv4_af = profile.get('ipv4_unicast_af', {})
                        route_import = ipv4_af.get('route_import', {})
                        route_map = route_import.get('route_map', '')
                        if route_map:
                            route_map_hosts.setdefault(route_map, set()).add(_stem)
                        if route_map and route_map not in route_map_to_target:
                            route_map_to_target[route_map] = vrf_name
                        if route_map and vrf_name not in route_map_to_targets.setdefault(route_map, []):
                            route_map_to_targets[route_map].append(vrf_name)
                        if route_map:
                            _from = route_import.get('from_vrf') or []
                            _sources = route_map_sources.setdefault(route_map, {}).setdefault(str(vrf_name), [])
                            for _src in (_from if isinstance(_from, list) else [_from]):
                                if str(_src) not in _sources:
                                    _sources.append(str(_src))
            
            # Collect the prefix-lists of the device as the role takes them:
            # common_policies, as a rule of a group, and over them, by name,
            # those of policies. An expression says nothing here.
            # Tolerate empty prefix-lists and non-dict bookkeeping entries
            # such as 'type' (ipv6 lists), as check-subnet-leak does.
            prefix_lists = {}
            for _policies in (device_data.get('common_policies'), device_data.get('policies')):
                _lists = _policies.get('prefix_list') if isinstance(_policies, dict) else _policies
                if isinstance(_lists, dict):
                    prefix_lists.update(_lists)
                elif _lists:
                    unknown_hosts.add(_stem)
            for pl_name, pl_entries in prefix_lists.items():
                if isinstance(pl_entries, str) or isinstance(pl_entries, dict) and any('{{' in str(_e.get('match')) for _e in pl_entries.values() if isinstance(_e, dict)):
                    unknown_hosts.add(_stem)
                for entry in pl_entries.values() if isinstance(pl_entries, dict) else ():
                    if isinstance(entry, dict) and entry.get('match'):
                        leaking_hosts.setdefault(pl_name, {}).setdefault(entry['match'], set()).add(_stem)
        except:
            continue
    
    # Now match prefix_lists with route_maps (no file I/O needed).
    for pl_name, subnets in leaking_hosts.items():
        if pl_name in route_map_to_target:
            target_vrf = route_map_to_target[pl_name]
            for subnet, hosts in subnets.items():
                if subnet not in leaked_subnets:
                    leaked_subnets[subnet] = {
                        'target_vrf': target_vrf,
                        # One prefix-list entry leaks to every VRF that
                        # imports through the route-map of that name
                        'target_vrfs': sorted(route_map_to_targets.get(pl_name) or [target_vrf], key=str),
                        # Each of them imports from the VRFs its BGP profile
                        # names, and profiles that import from different
                        # VRFs can share a route-map name: the entry reaches
                        # a target only for a subnet of one of its sources
                        'target_sources': {_t: sorted(_s) for _t, _s in sorted((route_map_sources.get(pl_name) or {}).items())},
                        'route_map': pl_name
                    }
                    # The devices that import through it and whose
                    # prefix-list does not have the subnet
                    if route_map_hosts[pl_name] - hosts - unknown_hosts:
                        leaked_subnets[subnet]['not_on'] = sorted(route_map_hosts[pl_name] - hosts - unknown_hosts)
    
    print(json.dumps({'success': True, 'leaked_subnets': leaked_subnets}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    "check-subnet-leak")
        # Check if a subnet is already leaked to any VRF
        read_post_body
        export POST_DATA
        python3 << 'PYTHON'
import json
import yaml  # PyYAML - faster for read-only operations
import os
import glob

class _HostLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    pass
# A value that ansible-vault encrypted (!vault) is no reason to leave out the device
_HostLoader.add_multi_constructor('!', lambda _loader, _tag, _node: _node.value if isinstance(_node, yaml.ScalarNode) else None)

try:
    params = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    params = {}

subnet = params.get('subnet', '')

if not subnet:
    print(json.dumps({'success': False, 'error': 'Missing subnet'}))
    exit()

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = f"{ansible_dir}/inventory/host_vars"
bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"

# Build route_map -> target_vrf mapping from bgp_profiles
try:
    with open(bgp_file, 'r') as f:
        bgp_data = yaml.load(f, Loader=_HostLoader)
    
    profiles = bgp_data.get('bgp_profiles', {})
    
    # Single pass: collect both route_map->target_vrf mapping AND check prefix-lists
    route_map_to_target = {}
    leaked_to = None
    route_map_found = None
    all_prefix_list_matches = []  # Store all matches to check after we have route_map mapping

    # host_vars may use either extension; .yaml wins when both exist
    _seen_hosts = set()
    for yaml_file in glob.glob(f"{host_vars_dir}/*.yaml") + glob.glob(f"{host_vars_dir}/*.yml"):
        _stem = os.path.splitext(os.path.basename(yaml_file))[0]
        if _stem in _seen_hosts:
            continue
        _seen_hosts.add(_stem)
        try:
            with open(yaml_file, 'r') as f:
                device_data = yaml.load(f, Loader=_HostLoader)
            if not device_data:
                continue
            
            # Part 1: Build route_map -> target_vrf mapping
            vrfs = device_data.get('vrfs') or {}
            for vrf_name, vrf_config in vrfs.items():
                if isinstance(vrf_config, dict):
                    bgp = vrf_config.get('bgp', {})
                    bgp_profile = bgp.get('bgp_profile', '')
                    if bgp_profile in profiles:
                        profile = profiles[bgp_profile]
                        ipv4_af = profile.get('ipv4_unicast_af', {})
                        route_import = ipv4_af.get('route_import', {})
                        route_map = route_import.get('route_map', '')
                        if route_map:
                            route_map_to_target[route_map] = vrf_name
            
            # Part 2: Check prefix-lists for subnet match
            policies = device_data.get('policies', {})
            prefix_lists = policies.get('prefix_list', {})
            
            for pl_name, pl_entries in prefix_lists.items():
                if isinstance(pl_entries, dict):
                    for seq, entry in pl_entries.items():
                        if isinstance(entry, dict) and entry.get('match') == subnet:
                            all_prefix_list_matches.append(pl_name)
        except:
            continue
    
    # Now resolve matches
    for pl_name in all_prefix_list_matches:
        route_map_found = pl_name
        if pl_name in route_map_to_target:
            leaked_to = route_map_to_target[pl_name]
            break
    
    print(json.dumps({
        'success': True,
        'leaked': leaked_to is not None,
        'target_vrf': leaked_to,
        'route_map': route_map_found
    }))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    "get-leaking-targets")
        # Get VRFs that can receive leaked routes (from a source VRF)
        python3 << 'PYTHON'
import json
import yaml  # PyYAML - faster for read-only operations
import os
import glob

class _HostLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    pass
# A value that ansible-vault encrypted (!vault) is no reason to leave out the device
_HostLoader.add_multi_constructor('!', lambda _loader, _tag, _node: _node.value if isinstance(_node, yaml.ScalarNode) else None)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"
host_vars_dir = f"{ansible_dir}/inventory/host_vars"

try:
    with open(bgp_file, 'r') as f:
        data = yaml.load(f, Loader=_HostLoader) or {}
    
    profiles = data.get('bgp_profiles') or {}
    
    # Build profile -> route_map mapping
    profile_route_map = {}
    for profile_name, profile in profiles.items():
        ipv4_af = (profile or {}).get('ipv4_unicast_af') or {}
        route_import = ipv4_af.get('route_import') or {}
        from_vrfs = route_import.get('from_vrf') or []
        route_map = route_import.get('route_map', '')
        if from_vrfs and route_map:
            profile_route_map[profile_name] = {
                'from_vrfs': from_vrfs,
                'route_map': route_map
            }
    
    # Scan host_vars to find which VRF uses which profile
    # (host_vars may use either extension; .yaml wins when both exist)
    vrf_profile_map = {}  # vrf_name -> profile_name
    _seen_hosts = set()
    for yaml_file in glob.glob(f"{host_vars_dir}/*.yaml") + glob.glob(f"{host_vars_dir}/*.yml"):
        _stem = os.path.splitext(os.path.basename(yaml_file))[0]
        if _stem in _seen_hosts:
            continue
        _seen_hosts.add(_stem)
        try:
            with open(yaml_file, 'r') as f:
                device_data = yaml.load(f, Loader=_HostLoader)
            if not device_data:
                continue
            vrfs = device_data.get('vrfs') or {}
            for vrf_name, vrf_config in vrfs.items():
                if isinstance(vrf_config, dict):
                    bgp = vrf_config.get('bgp') or {}
                    bgp_profile = bgp.get('bgp_profile', '')
                    if bgp_profile and bgp_profile in profile_route_map:
                        vrf_profile_map[vrf_name] = bgp_profile
        except:
            continue
    
    # Build leaking_map: source_vrf -> [target_vrfs with route_map]
    leaking_map = {}
    for vrf_name, profile_name in vrf_profile_map.items():
        if profile_name in profile_route_map:
            info = profile_route_map[profile_name]
            for src_vrf in info['from_vrfs']:
                if src_vrf not in leaking_map:
                    leaking_map[src_vrf] = []
                # Check if this target VRF is already added
                existing = [x for x in leaking_map[src_vrf] if x['target_vrf'] == vrf_name]
                if not existing:
                    leaking_map[src_vrf].append({
                        'target_vrf': vrf_name,
                        'route_map': info['route_map']
                    })
    
    print(json.dumps({'success': True, 'leaking_map': leaking_map}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    "add-subnet-leak")
        # Add a subnet to prefix-list for leaking
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys
import glob

# Read POST data
try:
    params = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    params = {}

subnet = params.get('subnet', '')
route_map = params.get('route_map', '')

if not subnet or not route_map:
    print(json.dumps({'success': False, 'error': 'Missing subnet or route_map'}))
    sys.exit(0)

# Validate subnet before any write (the template renders it raw as a YAML key)
_subnet_net = _v_ip_network(subnet)
if _subnet_net is None:
    print(json.dumps({'success': False, 'error': f'Invalid subnet: {subnet}'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = f"{ansible_dir}/inventory/host_vars"

# Find all devices that have this prefix_list and add the subnet
devices_updated = []
errors = []

try:
    # Pass 1: load and validate every host_vars file, compute the new content
    # in memory; nothing is written until every target file staged cleanly
    # (host_vars may use either extension; .yaml wins when both exist)
    _loaded = []
    _seen_hosts = set()
    for yaml_file in glob.glob(f"{host_vars_dir}/*.yaml") + glob.glob(f"{host_vars_dir}/*.yml"):
        _stem = os.path.splitext(os.path.basename(yaml_file))[0]
        if _stem in _seen_hosts:
            continue
        _seen_hosts.add(_stem)
        with open(yaml_file, 'r') as f:
            content = f.read()
            device_data = yaml.load(content)
        _loaded.append((yaml_file, device_data))

    # Authoritative 'already leaked elsewhere' check under the lock: the
    # read-only check-subnet-leak action runs in a SEPARATE request, so two
    # admins can both pass it and leak the same subnet into two target VRFs.
    _bgp_file = f"{ansible_dir}/inventory/group_vars/all/bgp_profiles.yaml"
    _profiles = {}
    try:
        with open(_bgp_file, 'r') as _bf:
            _profiles = (yaml.load(_bf) or {}).get('bgp_profiles', {}) or {}
    except OSError:
        _profiles = {}
    _rm_to_target = {}
    _importing = []
    for yaml_file, device_data in _loaded:
        if not device_data:
            continue
        _vrfs = device_data.get('vrfs', {}) or {}
        if not hasattr(_vrfs, 'items'):
            continue
        for _vn, _vc in _vrfs.items():
            if not hasattr(_vc, 'get'):
                continue
            _bp_name = _vc.get('bgp', {}).get('bgp_profile', '') if hasattr(_vc.get('bgp', {}), 'get') else ''
            _prof = _profiles.get(_bp_name) if hasattr(_profiles, 'get') else None
            if hasattr(_prof, 'get'):
                _af = _prof.get('ipv4_unicast_af', {}) or {}
                _ri = _af.get('route_import', {}) if hasattr(_af, 'get') else {}
                _rm = _ri.get('route_map', '') if hasattr(_ri, 'get') else ''
                if _rm:
                    _rm_to_target[_rm] = _vn
                if _rm == route_map:
                    _importing.append(os.path.basename(yaml_file).rsplit('.', 1)[0])
    for yaml_file, device_data in _loaded:
        if not device_data:
            continue
        _pols = device_data.get('policies', {}) or {}
        _pls = _pols.get('prefix_list', {}) if hasattr(_pols, 'get') else {}
        if not hasattr(_pls, 'items'):
            continue
        for _pl_name, _pl_entries in _pls.items():
            if _pl_name == route_map or _pl_name not in _rm_to_target or not hasattr(_pl_entries, 'values'):
                continue
            for _entry in _pl_entries.values():
                if hasattr(_entry, 'get') and _entry.get('match') == subnet:
                    print(json.dumps({'success': False, 'error': f'Subnet {subnet} is already leaked to {_rm_to_target[_pl_name]} via prefix-list {_pl_name}', 'devices_updated': []}))
                    sys.exit(0)

    # With devices, only these get it: one that lacked the leak, or those that
    # had it for the subnet which this one replaces
    _only = set(params['devices']) if isinstance(params.get('devices'), list) else None
    if _only is not None:
        _importing = [_h for _h in _importing if _h in _only]
    _staged_writes = []
    _staged_hosts = []
    _pl_hosts = []
    _present_hosts = []
    _aside = {}         # Ansible reads another file of these: a folder, or a .yml beside the .yaml
    for yaml_file, device_data in _loaded:
        hostname = os.path.basename(yaml_file).rsplit('.', 1)[0]

        if not device_data:
            continue

        policies = device_data.get('policies', {}) or {}
        prefix_lists = policies.get('prefix_list', {}) if hasattr(policies, 'get') else {}

        if not hasattr(prefix_lists, 'get') or route_map not in prefix_lists or _only is not None and hostname not in _only:
            continue

        # This device has the prefix_list, add the subnet
        prefix_list = prefix_lists[route_map]

        # A None/list-valued policy cannot carry sequence entries
        if not hasattr(prefix_list, 'items'):
            continue
        _taken = _not_the_file_of_ansible(f"{ansible_dir}/inventory", hostname, f"subnet {subnet}")
        if _taken:
            _aside[hostname] = _taken
            continue
        _pl_hosts.append(hostname)

        # Find the next sequence number (increment by 10), skipping
        # non-numeric bookkeeping keys such as 'type' (ipv6 lists)
        _seq_keys = [seq for seq in prefix_list.keys() if str(seq).isdigit()]
        existing_seqs = [int(seq) for seq in _seq_keys]
        _next_num = max(existing_seqs) + 10 if existing_seqs else 10
        # Keep the new key the same type as the existing sequence keys
        if _seq_keys and all(isinstance(_k, int) for _k in _seq_keys):
            next_seq = _next_num
        else:
            next_seq = str(_next_num)

        # Check if subnet already exists
        subnet_exists = any(
            hasattr(entry, 'get') and entry.get('match') == subnet
            for entry in prefix_list.values()
        )

        if subnet_exists:
            _present_hosts.append(hostname)
            continue

        # Add the new entry (max_prefix_len follows the address family:
        # 32 for IPv4, 128 for IPv6)
        prefix_list[next_seq] = {
            'match': subnet,
            'max_prefix_len': _subnet_net.max_prefixlen
        }

        _staged_writes.append((device_data, yaml_file))
        _staged_hosts.append(hostname)

    # Without a prefix-list named like the route-map there is nowhere to add
    # the subnet; an empty success would read as a leak that does not exist.
    if not _pl_hosts and _aside:
        print(json.dumps({'success': False, 'error': f"Subnet {subnet} was not leaked. {_aside[min(_aside)]}", 'devices_updated': []}))
        sys.exit(0)
    if not _pl_hosts:
        _group_files = set(_leaks_by_list(f"{ansible_dir}/inventory", _loaded, route_map, None).values()) - set(os.path.relpath(_p, f"{ansible_dir}/inventory") for _p, _data in _loaded)
        if _group_files:
            _where = _ref_summary(sorted(_group_files), 3, ', ')
            print(json.dumps({'success': False, 'error': f"Subnet {subnet} was not leaked. The prefix-list {route_map} comes from {_where}, and NFA writes only the lists in the files of the devices. Add the subnet there, in Fabric Editor.", 'devices_updated': [], 'count': 0}))
            sys.exit(0)
        _no_device = 'No device has a' if _only is None else _ref_summary(sorted(map(str, _only)), 5, ', ') + ': there is no'
        print(json.dumps({'success': False, 'error': f"{_no_device} prefix-list named {route_map}, so subnet {subnet} was not leaked. NFA adds a leaked subnet to the prefix-list that has the same name as the import route-map; edit route-map {route_map} and its prefix-lists by hand in the device policies.", 'devices_updated': [], 'count': 0}))
        sys.exit(0)

    # Pass 2: write all files only after pass 1 succeeded for every device
    if _staged_writes:
        _atomic_write_many(yaml, _staged_writes)
    devices_updated = _staged_hosts

    if devices_updated:
        _message = f"Subnet {subnet} added to prefix-list {route_map} on {len(devices_updated)} device(s)"
    else:
        # count 0 with success means every such prefix-list already holds the subnet
        _message = f"Subnet {subnet} is already in prefix-list {route_map} on {len(_present_hosts)} device(s); nothing to add"
    _without = sorted(set(_importing) - set(_pl_hosts) - set(_aside))
    if _without:
        # One can have the entry in the prefix-list of its group
        _from_group = _leaks_by_list(f"{ansible_dir}/inventory", _loaded, route_map, subnet)
        _without = [_h for _h in _without if _h not in _from_group]
    _not_on = ''
    if _without:
        _more = f" and {len(_without) - 5} more" if len(_without) > 5 else ''
        _not_on = f"Not leaked on {', '.join(_without[:5])}{_more}: a VRF there imports through {route_map}, but there is no prefix-list of that name in the file of the device."
    if _aside:
        _not_on = f"{_not_on} Not leaked on {_ref_summary(sorted(_aside), 5, ', ')}: {_aside[min(_aside)]}.".strip()
    if _not_on:
        _message += '. ' + _not_on
    print(json.dumps({
        'success': True,
        'not_on': _not_on,
        'devices_updated': devices_updated,
        'count': len(devices_updated),
        'already_present': _present_hosts,
        'message': _message
    }))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e), 'devices_updated': devices_updated}))
PYTHON
        ;;
    "remove-subnet-leak")
        # Remove a subnet from prefix-list (exact inverse of add-subnet-leak)
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys
import glob

# Read POST data
try:
    params = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    params = {}

subnet = params.get('subnet', '')
route_map = params.get('route_map', '')

if not subnet or not route_map:
    print(json.dumps({'success': False, 'error': 'Missing subnet or route_map'}))
    sys.exit(0)

# Same validation as add-subnet-leak (entries are matched by the exact
# posted subnet string, mirroring add's duplicate check)
_subnet_net = _v_ip_network(subnet)
if _subnet_net is None:
    print(json.dumps({'success': False, 'error': f'Invalid subnet: {subnet}'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = f"{ansible_dir}/inventory/host_vars"

# Find all devices that have this prefix_list and remove the subnet
devices_updated = []
errors = []

try:
    # Pass 1: load every host_vars file and compute the new content in
    # memory; nothing is written until every target file staged cleanly
    # (host_vars may use either extension; .yaml wins when both exist)
    _loaded = []
    _seen_hosts = set()
    for yaml_file in glob.glob(f"{host_vars_dir}/*.yaml") + glob.glob(f"{host_vars_dir}/*.yml"):
        _stem = os.path.splitext(os.path.basename(yaml_file))[0]
        if _stem in _seen_hosts:
            continue
        _seen_hosts.add(_stem)
        with open(yaml_file, 'r') as f:
            content = f.read()
            device_data = yaml.load(content)
        _loaded.append((yaml_file, device_data))

    _staged_writes = []
    _staged_hosts = []
    _aside = {}         # Ansible reads another file of these: a folder, or a .yml beside the .yaml
    for yaml_file, device_data in _loaded:
        hostname = os.path.basename(yaml_file).rsplit('.', 1)[0]

        if not device_data:
            continue

        policies = device_data.get('policies', {}) or {}
        prefix_lists = policies.get('prefix_list', {}) if hasattr(policies, 'get') else {}

        if not hasattr(prefix_lists, 'get') or route_map not in prefix_lists:
            continue

        prefix_list = prefix_lists[route_map]

        # A None/list-valued policy cannot carry sequence entries
        if not hasattr(prefix_list, 'items'):
            continue

        # Collect the sequence keys carrying this subnet
        _remove_keys = [
            _seq for _seq, _entry in prefix_list.items()
            if hasattr(_entry, 'get') and _entry.get('match') == subnet
        ]

        if not _remove_keys:
            continue
        _taken = _not_the_file_of_ansible(f"{ansible_dir}/inventory", hostname, f"subnet {subnet}", "Remove")
        if _taken:
            _aside[hostname] = _taken
            continue

        for _seq in _remove_keys:
            del prefix_list[_seq]

        _staged_writes.append((device_data, yaml_file))
        _staged_hosts.append(hostname)

    # Pass 2: write all files only after pass 1 succeeded for every device
    if _staged_writes:
        _atomic_write_many(yaml, _staged_writes)
    devices_updated = _staged_hosts

    if devices_updated:
        _message = f"Subnet {subnet} removed from prefix-list {route_map} on {len(devices_updated)} device(s)"
    elif _aside:
        _message = f"Subnet {subnet} was not removed"
    else:
        # Idempotent: removing an absent entry is a no-op success
        _message = f"Subnet {subnet} was not present in prefix-list {route_map}; nothing to remove"
    # Only the files of the devices are written, and a list can come from a group
    _still = {_h: _where for _h, _where in _leaks_by_list(f"{ansible_dir}/inventory", _loaded, route_map, subnet).items() if _h not in _aside}
    _still_in = ''
    if _still:
        _still_in = f"{subnet} is still in the prefix-list {route_map} of {_ref_summary(sorted(_still), 5, ', ')}, which comes from {_ref_summary(sorted(set(_still.values())), 3, ', ')}. Remove the entry there, in Fabric Editor."
    if _aside:
        _still_in = f"{_still_in} Not removed on {_ref_summary(sorted(_aside), 5, ', ')}: {_aside[min(_aside)]}.".strip()
    if _still_in:
        _message += '. ' + _still_in
    print(json.dumps({
        'success': True,
        'still_in': _still_in,
        'devices_updated': devices_updated,
        'count': len(devices_updated),
        'message': _message
    }))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e), 'devices_updated': devices_updated}))
PYTHON
        ;;
    "save-dhcp-relay")
        # Save (create or update) DHCP relay entry
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    params = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    params = {}

device = params.get('device', '')
index = params.get('index')  # None for create, number for update
vrf = params.get('vrf', '')
interfaces = params.get('interfaces', [])
servers = params.get('servers', [])
upstream = params.get('upstream', [])
giaddr = params.get('giaddr', '')  # Optional gateway interface

if not device or not vrf:
    print(json.dumps({'success': False, 'error': 'Device and VRF are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

# dhcp_relay.j2 renders vrf, the interfaces and giaddr as mapping keys, so
# anything but a plain name would add YAML of its own to the device config
if not isinstance(vrf, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', vrf):
    print(json.dumps({'success': False, 'error': 'Invalid VRF name (allowed: letters, digits, _ . -)'}))
    sys.exit(0)
if giaddr is None or giaddr == '':
    giaddr = ''
elif not isinstance(giaddr, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', giaddr.strip()):
    print(json.dumps({'success': False, 'error': 'Invalid gateway interface (giaddr): enter one interface or VRF name (letters, digits, _ . -)'}))
    sys.exit(0)
else:
    giaddr = giaddr.strip()

# List-typed fields the template iterates: reject scalars (a bare string
# would render per-character) and validate entries before writing anything
interfaces = _v_str_list(interfaces)
if not interfaces:
    print(json.dumps({'success': False, 'error': 'interfaces must be a non-empty list'}))
    sys.exit(0)
for _if in interfaces:
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', _if):
        print(json.dumps({'success': False, 'error': 'Invalid interface name (allowed: letters, digits, _ . -)'}))
        sys.exit(0)
servers = _v_str_list(servers)
if not servers:
    print(json.dumps({'success': False, 'error': 'servers must be a non-empty list'}))
    sys.exit(0)
for _s in servers:
    if _v_ip_address(_s) is None:
        print(json.dumps({'success': False, 'error': f'Invalid DHCP server IP: {_s}'}))
        sys.exit(0)
    # dhcp_relay.j2 renders a server as an unquoted mapping key, so quoting
    # an all-decimal IPv6 address in the inventory would not keep the device
    # config from carrying it as a number
    if _nfa_yaml11_address_error(_s):
        print(json.dumps({'success': False, 'error': _nfa_yaml11_address_error(_s)}))
        sys.exit(0)
upstream = _v_str_list(upstream)
if upstream is None:
    print(json.dumps({'success': False, 'error': 'upstream must be a list'}))
    sys.exit(0)
for _u in upstream:
    if not re.match(r'^[A-Za-z0-9_./-]+$', _u):
        print(json.dumps({'success': False, 'error': f'Invalid upstream interface: {_u}'}))
        sys.exit(0)
# The role renders each of them as a key: one that is there twice stops Generate
interfaces, upstream = list(dict.fromkeys(interfaces)), list(dict.fromkeys(upstream))
import ipaddress
_addresses = [ipaddress.ip_address(_s) for _s in servers]
servers = [_s for _i, _s in enumerate(servers) if _addresses[_i] not in _addresses[:_i]]
# The names are rendered unquoted as well: true, on or 123 would be quoted
# here and still reach the device config as a boolean or a number
for _n in [vrf, giaddr] + interfaces + upstream:
    if _n and _nfa_yaml11_name_error(_n):
        print(json.dumps({'success': False, 'error': _nfa_yaml11_name_error(_n)}))
        sys.exit(0)
# The role needs at least one upstream interface per server group, but an
# empty list still renders and passes nv-validate, so it is refused here
if not upstream:
    print(json.dumps({'success': False, 'error': f'No upstream interface was given for VRF {vrf}; a DHCP relay needs at least one. The form derives it from the L3VNI VLAN (vxlan_int) of the VRF: reload the page and retry, define vxlan_int for the VRF if it has none, or add the relay in the Fabric Editor.'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = f"{ansible_dir}/inventory/host_vars"
host_file = f"{host_vars_dir}/{device}.yaml"

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    alt_file = f"{host_vars_dir}/{device}.yml"
    if os.path.exists(alt_file):
        host_file = alt_file

try:
    _conflict = _v_revision_conflict(host_file, params.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    # Load host_vars
    host_data = _host_file_data(yaml, host_file, device, 'dhcp_relay')
    os.makedirs(host_vars_dir, exist_ok=True)
    
    _relays = host_data.get('dhcp_relay') or []

    # Build relay entry. 'upstream' is always emitted (even empty):
    # dhcp_relay.j2 iterates relay.upstream without an 'is defined' guard,
    # so a missing key breaks the whole device render. giaddr is guarded.
    relay_entry = {
        'vrf': vrf,
        'interfaces': interfaces,
        'servers': servers,
        'upstream': upstream
    }
    if giaddr:
        relay_entry['giaddr'] = giaddr
    
    if index is not None:
        # An explicit index must address an existing entry: falling through
        # to append on a stale/out-of-range index (e.g. after a concurrent
        # delete shifted the list) would create a second entry for a VRF,
        # and dhcp_relay.j2 renders duplicate mapping keys (invalid NVUE YAML)
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(_relays):
            print(json.dumps({'success': False, 'error': 'DHCP relay entry not found (the list may have changed since the page was loaded); reload and retry'}))
            sys.exit(0)

    # NVUE keys DHCP relays by VRF: refuse a save that would leave two
    # entries for the same VRF (duplicate mapping key in the rendered config)
    for _i, _e in enumerate(_relays):
        if _i != index and hasattr(_e, 'get') and _e.get('vrf') == vrf:
            print(json.dumps({'success': False, 'error': f'A DHCP relay for VRF {vrf} already exists on this device; edit that entry instead'}))
            sys.exit(0)

    if index is not None:
        # Update existing in place: only the keys the form models are
        # written, so source_ip, agent and the comments of the entry stay.
        # A shape the form cannot show is refused instead of flattened.
        _old = _relays[index]
        _why = ''
        if not hasattr(_old, 'get'):
            _why = 'the stored entry is not a mapping'
        elif _old.get('server_groups'):
            _why = 'it uses named server groups (server_groups)'
        elif _old.get('giaddr') is not None and not isinstance(_old.get('giaddr'), str):
            _why = 'its gateway interface (giaddr) is a list or pins an address'
        if _why:
            print(json.dumps({'success': False, 'error': f'This DHCP relay cannot be edited here: {_why}. Edit inventory/host_vars/{os.path.basename(host_file)} in the Fabric Editor instead; nothing was changed.'}))
            sys.exit(0)
        for _k, _v in (('vrf', vrf), ('interfaces', interfaces), ('servers', servers), ('upstream', upstream)):
            # The page posts the interfaces in the order of its own list,
            # not the stored one. They render as mapping keys, so the same
            # members in another order are no change and the list stays.
            if _k == 'interfaces' and isinstance(_old.get(_k), list) and sorted(map(str, _old[_k])) == sorted(_v):
                continue
            if _k not in _old or _old[_k] != _v:
                _yaml_set(_old, _k, _v)
        # _yaml_set / _yaml_del: giaddr is the last key of the flat form, so
        # the comments that follow the entry in the file hang on it
        if giaddr:
            if _old.get('giaddr') != giaddr:
                _yaml_set(_old, 'giaddr', giaddr)
        elif 'giaddr' in _old:
            _yaml_del(_old, 'giaddr')
    else:
        # Create new, in front of the comment lines that introduce what follows
        _taken = _inherited_problem(os.path.join(ansible_dir, 'inventory'), device, host_data, 'dhcp_relay')
        if _taken:
            print(json.dumps({'success': False, 'error': _taken + '. Nothing was changed.'}))
            sys.exit(0)
        _yaml_set(host_data, 'dhcp_relay', list(_relays) + [relay_entry])
    
    # Write back
    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(host_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, host_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            yaml.dump(host_data, _tmp_f)
        shutil.move(_tmp_path, host_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise
    
    print(json.dumps({'success': True, 'message': 'DHCP relay saved'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    "delete-dhcp-relay")
        # Delete DHCP relay entry
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    params = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    params = {}

device = params.get('device', '')
index = params.get('index')

if not device or index is None:
    print(json.dumps({'success': False, 'error': 'Device and index are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_vars_dir = f"{ansible_dir}/inventory/host_vars"
host_file = f"{host_vars_dir}/{device}.yaml"

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    alt_file = f"{host_vars_dir}/{device}.yml"
    if os.path.exists(alt_file):
        host_file = alt_file

try:
    _conflict = _v_revision_conflict(host_file, params.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    # Load host_vars
    host_data = _host_file_data(yaml, host_file, device, 'dhcp_relay', 'Remove') if os.path.exists(host_file) else {}
    
    if 'dhcp_relay' not in host_data or not isinstance(index, int) or index < 0 or index >= len(host_data['dhcp_relay']):
        print(json.dumps({'success': False, 'error': 'DHCP relay entry not found'}))
        sys.exit(0)
    
    # Delete the entry, and the key with the last one. The comment lines that
    # follow introduce the next section and stay.
    _yaml_drop_item(host_data, 'dhcp_relay', index)
    
    # Write back
    _tmp_fd, _tmp_path = tempfile.mkstemp(dir=os.path.dirname(host_file), suffix='.tmp')
    _nfa_mode_floor(_tmp_fd, host_file)
    try:
        with os.fdopen(_tmp_fd, 'w') as _tmp_f:
            yaml.dump(host_data, _tmp_f)
        shutil.move(_tmp_path, host_file)
    except:
        if os.path.exists(_tmp_path): os.unlink(_tmp_path)
        raise
    
    print(json.dumps({'success': True, 'message': 'DHCP relay deleted'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    "save-evpn-mh")
        # Save EVPN Multihoming configuration
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    params = json.loads(os.environ.get('POST_DATA') or '{}')
    device = params.get('device', '')
    evpn_mh = params.get('evpn_mh', {})
    
    if not device:
        print(json.dumps({'success': False, 'error': 'Device is required'}))
        sys.exit(0)

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
        print(json.dumps({'success': False, 'error': 'Invalid device name'}))
        sys.exit(0)

    if not evpn_mh.get('sysmac'):
        print(json.dumps({'success': False, 'error': 'System MAC is required'}))
        sys.exit(0)

    if not _v_mac(evpn_mh.get('sysmac')):
        print(json.dumps({'success': False, 'error': 'Invalid system MAC (expected xx:xx:xx:xx:xx:xx)'}))
        sys.exit(0)

    # A request without df_preference leaves the key of a stored evpn_mh as it
    # is: the role renders no df-preference for a block without it. 50000 is
    # only the default of a block that is created.
    df_given = 'df_preference' in evpn_mh
    df_preference = _v_int_range(evpn_mh.get('df_preference', 50000), 1, 65535)
    if df_preference is None:
        print(json.dumps({'success': False, 'error': 'Invalid DF preference (must be 1-65535)'}))
        sys.exit(0)

    ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
    host_file = f"{ansible_dir}/inventory/host_vars/{device}.yaml"

    # Try .yml if .yaml doesn't exist
    if not os.path.exists(host_file):
        alt_file = f"{ansible_dir}/inventory/host_vars/{device}.yml"
        if os.path.exists(alt_file):
            host_file = alt_file

    _conflict = _v_revision_conflict(host_file, params.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    host_data = _host_file_data(yaml, host_file, device, 'evpn_mh')
    os.makedirs(os.path.dirname(host_file), exist_ok=True)

    # Set evpn_mh: update an existing mapping in place so its other keys
    # and comments stay
    current_mh = host_data.get('evpn_mh')
    if isinstance(current_mh, dict):
        current_mh['sysmac'] = evpn_mh.get('sysmac')
        if df_given:
            current_mh['df_preference'] = df_preference
    else:
        _yaml_set(host_data, 'evpn_mh', {
            'sysmac': evpn_mh.get('sysmac'),
            'df_preference': df_preference
        })
    
    # Write back. The generated file is read back first: one that no YAML
    # parser reads is refused and the host file stays as it is.
    _atomic_write_many(yaml, [(host_data, host_file)])
    
    print(json.dumps({'success': True, 'message': 'EVPN Multihoming saved'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    "delete-evpn-mh")
        # Delete EVPN Multihoming configuration
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    params = json.loads(os.environ.get('POST_DATA') or '{}')
    device = params.get('device', '')
    
    if not device:
        print(json.dumps({'success': False, 'error': 'Device is required'}))
        sys.exit(0)

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
        print(json.dumps({'success': False, 'error': 'Invalid device name'}))
        sys.exit(0)

    ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
    host_file = f"{ansible_dir}/inventory/host_vars/{device}.yaml"

    # Try .yml if .yaml doesn't exist
    if not os.path.exists(host_file):
        alt_file = f"{ansible_dir}/inventory/host_vars/{device}.yml"
        if os.path.exists(alt_file):
            host_file = alt_file

    if not os.path.exists(host_file):
        print(json.dumps({'success': False, 'error': f'Host file not found: {device}.yaml'}))
        sys.exit(0)

    host_data = _host_file_data(yaml, host_file, device, 'evpn_mh', 'Remove')

    if 'evpn_mh' not in host_data:
        print(json.dumps({'success': False, 'error': 'EVPN Multihoming not configured'}))
        sys.exit(0)
    
    # The role renders the Ethernet segment of a bond only while evpn_mh is
    # defined, so bonds that carry an EVPN MH ID keep it from being deleted
    _es_bonds = []
    if hasattr(host_data.get('bonds'), 'items'):
        _es_bonds = [str(_bn) for _bn, _bc in host_data['bonds'].items()
                     if hasattr(_bc, 'get') and _bc.get('evpn_mh_id') is not None]
    if _es_bonds and not _v_evpn_mh_in_group_vars(ansible_dir, yaml):
        print(json.dumps({
            'success': False,
            'error': f'Cannot delete EVPN Multihoming on {device}: {len(_es_bonds)} bond(s) still carry an EVPN MH ID (' + ', '.join(_es_bonds) + '). Without EVPN Multihoming they would be generated as plain bonds with no Ethernet segment. Clear EVPN MH ID on these bonds first.',
            'bonds': _es_bonds}))
        sys.exit(0)

    # Delete evpn_mh
    _yaml_del(host_data, 'evpn_mh')
    
    # Write back. The generated file is read back first: one that no YAML
    # parser reads is refused and the host file stays as it is.
    _atomic_write_many(yaml, [(host_data, host_file)])
    
    print(json.dumps({'success': True, 'message': 'EVPN Multihoming deleted'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    create-bond)
        # Create a new bond interface
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import sys
import os

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    try:
        data = json.loads(sys.stdin.read())
    except:
        print(json.dumps({'success': False, 'error': 'Invalid JSON data'}))
        sys.exit(0)

device = data.get('device', '')
bond_name = data.get('bond_name', '')
profile = data.get('profile', '')
mh_id = data.get('evpn_mh_id', '')
bond_mode = data.get('bond_mode', 'lacp')
lacp_bypass = data.get('lacp_bypass', False)
description = data.get('description', '')

if not device or not bond_name:
    print(json.dumps({'success': False, 'error': 'Device and bond name are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_file = f"{ansible_dir}/inventory/host_vars/{device}.yaml"

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    alt_file = f"{ansible_dir}/inventory/host_vars/{device}.yml"
    if os.path.exists(alt_file):
        host_file = alt_file

try:
    # Load host file
    host_data = _host_file_data(yaml, host_file, device, 'bonds')
    
    # Initialize bonds if not exists
    _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'bonds')
    
    # Check if bond already exists
    if bond_name in host_data['bonds']:
        print(json.dumps({'success': False, 'error': f'Bond {bond_name} already exists'}))
        sys.exit(0)

    _name_err = _v_new_bond_name_error(bond_name, _with_inherited(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces', 'vrfs'))
    if _name_err:
        print(json.dumps({'success': False, 'error': _name_err}))
        sys.exit(0)

    mh_id, _mh_err = _v_evpn_mh_id(mh_id, bond_name, host_data['bonds'])
    if _mh_err:
        print(json.dumps({'success': False, 'error': _mh_err}))
        sys.exit(0)
    
    # Without evpn_mh the role renders the bond with no Ethernet segment
    if mh_id is not None and 'evpn_mh' not in host_data and not _v_evpn_mh_in_group_vars(ansible_dir, yaml):
        print(json.dumps({'success': False, 'error': f'EVPN MH ID {mh_id} needs EVPN Multihoming, which is not configured on {device}: bond {bond_name} would be generated as a plain bond with no Ethernet segment. Configure EVPN Multihoming on {device} first, or leave EVPN MH ID empty.'}))
        sys.exit(0)

    # Create bond entry
    bond_entry = {}
    
    if profile:
        bond_entry['sw_port_profile'] = _nfa_yaml11_ref(yaml, 'sw_port_profiles', profile)
    
    if mh_id is not None:
        bond_entry['evpn_mh_id'] = mh_id
    
    if bond_mode and bond_mode != 'lacp':
        # A role's bonding_ports.j2 may read bonds[<bond>].mode (== "static"),
        # so persist the protocol mode under 'mode', not 'bond_mode'.
        bond_entry['mode'] = bond_mode
    
    if lacp_bypass:
        bond_entry['lacp_bypass'] = True
    
    if description:
        bond_entry['description'] = description
    
    # Empty bond_members - will be added later
    bond_entry['bond_members'] = []
    
    _yaml_set(host_data['bonds'], bond_name, bond_entry)
    
    # Write back. The generated file is read back first: one that no YAML
    # parser reads is refused and the host file stays as it is.
    _atomic_write_many(yaml, [(host_data, host_file)])
    
    print(json.dumps({'success': True, 'message': f'Bond {bond_name} created'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    delete-bond)
        # Delete a bond interface
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import sys
import os

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    try:
        data = json.loads(sys.stdin.read())
    except:
        print(json.dumps({'success': False, 'error': 'Invalid JSON data'}))
        sys.exit(0)

device = data.get('device', '')
bond_name = data.get('name', '')

if not device or not bond_name:
    print(json.dumps({'success': False, 'error': 'Device and bond name are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_file = f"{ansible_dir}/inventory/host_vars/{device}.yaml"

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    alt_file = f"{ansible_dir}/inventory/host_vars/{device}.yml"
    if os.path.exists(alt_file):
        host_file = alt_file

try:
    # The page may show a bond that a colleague has given to another server since
    _conflict = _v_revision_conflict(host_file, data.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    host_data = _host_file_data(yaml, host_file, device, bond_name, 'Remove')
    
    if 'bonds' not in host_data or bond_name not in host_data['bonds']:
        print(json.dumps({'success': False, 'error': f'Bond {bond_name} not found'}))
        sys.exit(0)
    
    # The comment lines that introduce the next bond or section stay, and the
    # last bond takes the bonds key with it
    _yaml_drop(host_data, 'bonds', [bond_name], True)
    
    # The generated file is read back first: one that no YAML parser reads
    # is refused and the host file stays as it is
    _atomic_write_many(yaml, [(host_data, host_file)])
    
    print(json.dumps({'success': True, 'message': f'Bond {bond_name} deleted'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    delete-subinterface)
        # Delete a subinterface
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import sys
import os

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    try:
        data = json.loads(sys.stdin.read())
    except:
        print(json.dumps({'success': False, 'error': 'Invalid JSON data'}))
        sys.exit(0)

device = data.get('device', '')
subif_name = data.get('name', '')  # e.g., swp1.1001

if not device or not subif_name:
    print(json.dumps({'success': False, 'error': 'Device and subinterface name are required'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

# Parse parent interface and subif ID
if '.' not in subif_name:
    print(json.dumps({'success': False, 'error': 'Invalid subinterface name format'}))
    sys.exit(0)

parts = subif_name.rsplit('.', 1)
parent_if = parts[0]
subif_id = parts[1]

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_file = f"{ansible_dir}/inventory/host_vars/{device}.yaml"

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    alt_file = f"{ansible_dir}/inventory/host_vars/{device}.yml"
    if os.path.exists(alt_file):
        host_file = alt_file

try:
    _conflict = _v_revision_conflict(host_file, data.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    host_data = _host_file_data(yaml, host_file, device, subif_name, 'Remove')
    
    # Refuse while a Fabric Exit peer lives on this subinterface: the peer
    # stays where it is defined (vrfs.<vrf>.bgp.peers of this device, or the
    # shared BGP profile) and keeps rendering as a neighbor with no interface
    # in its subnet. Fabric Exit removes the two together.
    _ifaces = host_data.get('interfaces') if hasattr(host_data, 'get') else None
    _iface = _ifaces.get(parent_if) if hasattr(_ifaces, 'get') else None
    _subs = _iface.get('subinterfaces') if hasattr(_iface, 'get') else None
    _sub_cfg = None
    if hasattr(_subs, 'get'):
        _sub_cfg = _subs.get(subif_id)
        if _sub_cfg is None and str(subif_id).isdigit():
            _sub_cfg = _subs.get(int(subif_id))
    if _sub_cfg is not None:
        _ext = _subif_external_peers(
            host_data, _load_group_all(f"{ansible_dir}/inventory", yaml, 'bgp_profiles.yaml', 'bgp_profiles'), _sub_cfg)
        if _ext:
            print(json.dumps({
                'success': False,
                'error': f'Subinterface {subif_name} carries the Fabric Exit BGP peer ' + ', '.join(_e['peer'] for _e in _ext)
                         + f' (VRF {_ext[0]["vrf"]}, profile {_ext[0]["bgp_profile"]}, peer group {_ext[0]["peer_group"]}).'
                         + ' Delete the peer on the Fabric Exit page instead - that removes the peer and this subinterface together.',
                'references': _ext
            }))
            sys.exit(0)

    deleted = False
    
    # Check in interfaces -> parent -> subinterfaces. A port or a
    # subinterfaces key that is written without a value holds none.
    if 'interfaces' in host_data and parent_if in host_data['interfaces']:
        iface = _yaml_own_copy(host_data, host_data['interfaces'], parent_if, 'subinterfaces')
        _dsubs = iface.get('subinterfaces') if hasattr(iface, 'get') else None
        _dkey = None
        if hasattr(_dsubs, 'get'):
            if subif_id in _dsubs:
                _dkey = subif_id
            else:
                # Try numeric key
                try:
                    if int(subif_id) in _dsubs:
                        _dkey = int(subif_id)
                except ValueError:
                    pass
        if _dkey is not None:
            # _yaml_del / _yaml_del_in leave the comment lines that follow
            # the sub-interface in the file, behind what is left. A port
            # whose only key was subinterfaces stays as an empty mapping:
            # ruamel writes an emptied block as {} at column 0 when the port
            # carries a comment (on its key line, or on a line above
            # subinterfaces), and no YAML parser reads that file. _yaml_keep
            # writes the empty mapping next to the port name and keeps the
            # comment lines behind it.
            if len(_dsubs) > 1:
                _yaml_drop(iface, 'subinterfaces', [_dkey])
            elif len(iface) > 1:
                _yaml_del_in(iface, 'subinterfaces', _dkey)
                del iface['subinterfaces']
            else:
                _yaml_keep(host_data['interfaces'], parent_if, [])
            deleted = True
    
    if not deleted:
        print(json.dumps({'success': False, 'error': f'Subinterface {subif_name} not found'}))
        sys.exit(0)
    
    # The generated file is read back first: one that no YAML parser reads
    # is refused and the host file stays as it is
    _atomic_write_many(yaml, [(host_data, host_file)])
    
    print(json.dumps({'success': True, 'message': f'Subinterface {subif_name} deleted'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    update-interface)
        # Update interface or bond settings
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import sys
import os

# ruamel writes a block list or mapping that lost its last entry as [] or {}
# at column 0 when its key carries a comment (on the key line, or on a line
# between the key and the first entry), and no YAML parser reads that file.
# _yaml_keep writes the empty value next to its key and keeps the comment
# lines behind it.
def _keep_members(_bond, _left):
    # bond_members shrunk to the members in _left. For a list that starts at
    # the column of its key, which is how every save writes it, ruamel holds
    # the lines between a commented key and the first member as an empty
    # list instead of None. _yaml_keep takes only lines away from there, and
    # ruamel then writes the emptied list without the line break after the
    # value that follows it: a file that does not parse, or one that ends
    # without a line break.
    _yaml_keep(_bond, 'bond_members', _left)
    _toks = _bond.ca.items.get('bond_members') if hasattr(_bond, 'ca') else None
    if not _left and _toks and len(_toks) > 3 and _toks[3] is not None and not _toks[3]:
        _toks[3] = None

def _leave_bond(_bond, _member):
    # Takes _member out of bond_members. The comments of the members that
    # stay and the lines after the list stay as well.
    _members = _bond['bond_members']
    if isinstance(_members, list):
        _keep_members(_bond, [_m for _m in _members if _m != _member])
    else:
        # Not a list: there is no member to take out, and the save fails
        # before anything is written
        _members.remove(_member)

def _port_stanza(_ports, _name):
    # The mapping of a port. A port written without a value (swp30:) loads
    # as None: it is edited as an empty mapping, which _keep_emptied puts in
    # the file once it holds a key.
    _stanza = _ports[_name]
    return {} if _stanza is None else _yaml_own_copy(host_data, _ports, _name)

def _keep_emptied(_parent, _key, _edited=None):
    # For a port or sub-interface stanza after its keys were removed: one
    # that is left without a key stays in the file as an empty mapping.
    # A port written without a value (_edited is its mapping from
    # _port_stanza) stays that way while it holds no key, so a save that
    # sets nothing leaves the file as it is. _yaml_set: the lines that
    # follow the port in the file go behind its new keys.
    if _parent[_key] is None and _edited is not None:
        if _edited:
            _yaml_set(_parent, _key, _edited)
        return
    _stanza = _parent[_key]
    if hasattr(_stanza, 'ca') and not _stanza:
        _yaml_keep(_parent, _key, [])

# Read POST data
try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    try:
        data = json.loads(sys.stdin.read())
    except:
        print(json.dumps({'success': False, 'error': 'Invalid JSON data'}))
        sys.exit(0)

device = data.get('device', '')
interface_name = data.get('interface_name', '')
interface_type = data.get('interface_type', '')  # 'l2', 'l3', 'subif', 'bond'
description = data.get('description', '')

if not device or not interface_name:
    print(json.dumps({'success': False, 'error': 'Missing device or interface_name'}))
    sys.exit(0)

if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
    print(json.dumps({'success': False, 'error': 'Invalid device name'}))
    sys.exit(0)

# interface_name becomes a YAML key the templates render raw - same charset
# check the bond member names below already get
if not re.match(r'^[A-Za-z0-9_./-]+$', str(interface_name)):
    print(json.dumps({'success': False, 'error': f'Invalid interface name: {interface_name}'}))
    sys.exit(0)
# ... and unquoted: true, null or 123 would not reach the device as a name
_name_error = _nfa_yaml11_name_error(interface_name)
if _name_error:
    print(json.dumps({'success': False, 'error': _name_error}))
    sys.exit(0)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
host_file = f"{ansible_dir}/inventory/host_vars/{device}.yaml"

# Try .yml if .yaml doesn't exist
if not os.path.exists(host_file):
    alt_file = f"{ansible_dir}/inventory/host_vars/{device}.yml"
    if os.path.exists(alt_file):
        host_file = alt_file

try:
    _conflict = _v_revision_conflict(host_file, data.get('expected_revision'))
    if _conflict:
        print(json.dumps(_conflict))
        sys.exit(0)

    # Load host file
    host_data = _host_file_data(yaml, host_file, device, 'bonds' if interface_type == 'bond' else 'interfaces')

    def _refuse(_why):
        print(json.dumps({'success': False, 'error': _why + '. Nothing was changed.'}))
        sys.exit(0)

    def _set_or_drop(_stanza, _key, _value):
        # A new key goes in front of the comment lines that introduce the next
        # port, and those of a key that goes stay
        if _value:
            _yaml_set(_stanza, _key, _value)
        elif _key in _stanza:
            _yaml_del(_stanza, _key)

    def _check_address(_ip, _vrf, _stored):
        # Only an address that this save changes: a port that already has such
        # a one stays editable
        if _ip and (str(_stored.get('ip') or '') != str(_ip) or str(_stored.get('vrf') or 'default') != str(_vrf or 'default')):
            _why = _port_address_problem(host_data, _load_group_all(f"{ansible_dir}/inventory", yaml, 'vlan_profiles.yaml', 'vlan_profiles'),
                                         interface_name, _ip, _vrf)
            if _why:
                _refuse(_why)

    _fabric = _fabric_port_reasons(ansible_dir, device, host_data) if interface_type in ('bond', 'bond-member', 'l2') else {}
    _note = ''

    # The comment lines behind the port or bond introduce the next one. ruamel has
    # them on its last key: aside while the keys change, also down to none.
    _section = 'bonds' if interface_type == 'bond' else 'interfaces'
    _edited = interface_name.rsplit('.', 1)[0] if interface_type == 'subif' else interface_name
    _behind = ''
    if hasattr(host_data.get(_section), 'ca') and _edited in host_data[_section]:
        try:
            _behind = _yaml_tail_take(host_data[_section], _edited)
        except Exception:
            pass

    if interface_type == 'bond':
        # Update bond
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'bonds')
        if interface_name not in host_data['bonds']:
            _name_err = _v_new_bond_name_error(interface_name, _with_inherited(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces', 'vrfs'))
            if _name_err:
                print(json.dumps({'success': False, 'error': _name_err}))
                sys.exit(0)
            _yaml_set(host_data['bonds'], interface_name, {})
        
        bond = _yaml_own_copy(host_data, host_data['bonds'], interface_name)
        
        # Update profile
        profile = data.get('profile', '')
        if str(profile) != str(bond.get('sw_port_profile') or ''):
            _note = _missing_vlan_note(f"{ansible_dir}/inventory", yaml, host_data, device, profile)
        _set_or_drop(bond, 'sw_port_profile', _nfa_yaml11_ref(yaml, 'sw_port_profiles', profile) if profile else None)
        
        # Update description
        _set_or_drop(bond, 'description', description)
        
        # Update bond_members (validate: dedup, valid names, not in another bond,
        # and strip each member's own L2/L3 keys since it becomes a bond slave)
        raw_members = data.get('bond_members', []) or []
        seen = set()
        members = []
        for m in raw_members:
            m = str(m).strip()
            if not m or m in seen:
                continue
            if not re.match(r'^[A-Za-z0-9_./-]+$', m):
                print(json.dumps({'success': False, 'error': f'Invalid bond member name: {m}'}))
                sys.exit(0)
            # bonding_ports.j2 renders a member as an unquoted key
            if _nfa_yaml11_name_error(m):
                print(json.dumps({'success': False, 'error': _nfa_yaml11_name_error(m)}))
                sys.exit(0)
            seen.add(m)
            members.append(m)
        # Reject members already enslaved by a different bond
        for other_name, other_bond in (host_data.get('bonds') or {}).items():
            if other_name == interface_name or not hasattr(other_bond, 'get'):
                continue
            other_members = other_bond.get('bond_members') or []
            for m in members:
                if m in other_members:
                    print(json.dumps({'success': False, 'error': f'Member {m} is already in bond {other_name}'}))
                    sys.exit(0)
        # ipv6/ipv6_nd are L3 keys this form does not show. The strip below
        # would take the vrf of such a port and leave its IPv6 address behind
        # in the default VRF, so it is refused instead of rewritten.
        # Only a save that would change the port is refused: one that already
        # is a member and has nothing to strip stays as it is, so the bond and
        # its other members remain editable.
        _ifaces = host_data.get('interfaces')
        _old_members = bond.get('bond_members')
        _old_members = [str(_m) for _m in _old_members] if isinstance(_old_members, list) else []
        for m in members:
            _why = _no_bond_member_reason(m, host_data, _fabric) if m not in _old_members else None
            if _why:
                _refuse(f'{_why}, so it cannot be a member of bond {interface_name}')
        for m in members:
            mi = _ifaces.get(m) if hasattr(_ifaces, 'get') else None
            _v6_keys = [k for k in ('ipv6', 'ipv6_nd') if hasattr(mi, 'get') and mi.get(k) is not None]
            if not _v6_keys:
                continue
            _strip_keys = [k for k in ('sw_port_profile', 'ip', 'vrf') if k in mi]
            if m not in _old_members:
                print(json.dumps({'success': False, 'error': f"{m} has IPv6 settings ({', '.join(_v6_keys)}) that this form does not edit, so it cannot be made a member of bond {interface_name}. Nothing was changed. Remove those keys in Fabric Editor first."}))
                sys.exit(0)
            if _strip_keys:
                print(json.dumps({'success': False, 'error': f"{m} has IPv6 settings ({', '.join(_v6_keys)}) that this form does not edit, and saving bond {interface_name} would remove its {', '.join(_strip_keys)}. Nothing was changed. Remove those keys in Fabric Editor first."}))
                sys.exit(0)
        # Strip each member's own L2/L3 keys
        if hasattr(_ifaces, 'get'):
            for m in members:
                mi = _ifaces.get(m)
                if hasattr(mi, 'pop') and any(_k in mi for _k in ('sw_port_profile', 'ip', 'vrf')):
                    mi = _yaml_own_copy(host_data, _ifaces, m)
                    for _k in ('sw_port_profile', 'ip', 'vrf'):
                        if _k in mi:
                            _yaml_del(mi, _k)
                    _keep_emptied(_ifaces, m)
        # Always keep the key (empty list when no members): bonding_ports.j2
        # iterates bonds[bond].bond_members without an 'is defined' guard, so
        # a missing key breaks the whole device render
        if not members and isinstance(bond.get('bond_members'), list) and bond['bond_members']:
            # The last members leave: the comments on the key and the lines
            # after the list stay behind the empty list
            _keep_members(bond, [])
        elif not isinstance(bond.get('bond_members'), list):
            _yaml_set(bond, 'bond_members', members)
        elif _old_members != members:
            # A list that already holds these members stays as it is written:
            # its comments and its layout are not this save's to change. A
            # changed one is rewritten in place (_yaml_set): the members that
            # stay keep their comments and the lines after the list stay
            # behind it.
            _yaml_set(bond, 'bond_members', members)
        
        # Update evpn_mh_id
        mh_id, _mh_err = _v_evpn_mh_id(data.get('evpn_mh_id', ''), interface_name, host_data['bonds'])
        if _mh_err:
            print(json.dumps({'success': False, 'error': _mh_err}))
            sys.exit(0)
        # Without evpn_mh the role renders the bond with no Ethernet segment.
        # Only a new or changed ID is refused: a bond that already carries
        # one stays editable, and its ID can be cleared.
        if (mh_id is not None and mh_id != _v_int_range(bond.get('evpn_mh_id'), 1, 16777215)
                and 'evpn_mh' not in host_data and not _v_evpn_mh_in_group_vars(ansible_dir, yaml)):
            print(json.dumps({'success': False, 'error': f'EVPN MH ID {mh_id} needs EVPN Multihoming, which is not configured on {device}: bond {interface_name} would be generated as a plain bond with no Ethernet segment. Configure EVPN Multihoming on {device} first, or leave EVPN MH ID empty.'}))
            sys.exit(0)
        _set_or_drop(bond, 'evpn_mh_id', mh_id)
        
        # Update lacp_bypass. bonding_ports.j2 renders lacp-bypass for every
        # value that is true for Ansible, so the key is written only when the
        # request asks for the other state: a hand-written yes, 1 or
        # "{{ var }}" (and a false or no) stays as it is.
        lacp_bypass = bool(data.get('lacp_bypass', False))
        if lacp_bypass != _nfa_yaml11_truth(bond.get('lacp_bypass')):
            if lacp_bypass:
                _yaml_set(bond, 'lacp_bypass', True)
            elif 'lacp_bypass' in _yaml_own_keys(bond):
                _yaml_del(bond, 'lacp_bypass')
            else:
                # The bond takes the flag from a merge key (<<): there is no
                # key of its own to remove, and only one of its own that says
                # false switches it off
                bond['lacp_bypass'] = False
    
    elif interface_type == 'breakout':
        # Physical port with breakout config
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces')
        if interface_name not in host_data['interfaces']:
            _yaml_set(host_data['interfaces'], interface_name, {})
        
        iface = _port_stanza(host_data['interfaces'], interface_name)
        
        # Update breakout. The ports it makes (swp10s0 ...) do not exist without
        # it, or with fewer of them: what is configured on them goes first.
        breakout = data.get('breakout', '')
        if str(breakout) != str(iface.get('breakout') or ''):
            _count = re.match('([0-9]+)x', str(breakout))
            _count = int(_count.group(1)) if _count and _count.group(1) != '1' else 0
            _lost = [_p for _p, _c in host_data['interfaces'].items() if _c]
            for _bn, _b in (host_data.get('bonds') or {}).items():
                _members = [str(_m) for _m in (_b.get('bond_members') if hasattr(_b, 'get') else None) or []]
                if _count and interface_name in _members:
                    _refuse(f'{interface_name} is a member of {_bn}, and would not exist with breakout {breakout}')
                _lost += _members
            _lost = [_p for _p in dict.fromkeys(_lost) if re.fullmatch(re.escape(interface_name) + 's[0-9]+', str(_p))
                     and int(str(_p).rsplit('s', 1)[1]) >= _count]
            if _lost:
                _refuse(', '.join(_lost) + f" {'is' if len(_lost) == 1 else 'are'} still configured, and would not exist " + (f'with breakout {breakout}' if breakout else 'without the breakout'))
        _set_or_drop(iface, 'breakout', breakout)
        
        # Update description
        _set_or_drop(iface, 'description', description)
        _keep_emptied(host_data['interfaces'], interface_name, iface)
    
    elif interface_type == 'bond-member':
        # Bond member - manage bond membership
        target_bond = data.get('target_bond', '')

        # target_bond becomes a YAML key the templates render raw
        if target_bond and not re.match(r'^[A-Za-z0-9_./-]+$', str(target_bond)):
            print(json.dumps({'success': False, 'error': f'Invalid bond name: {target_bond}'}))
            sys.exit(0)

        # With no bond chosen the rest of this branch would only remove the
        # port's own sw_port_profile/ip/vrf and report success
        if not target_bond:
            print(json.dumps({'success': False, 'error': f'No bond selected for {interface_name}. Nothing was changed. Select a bond, or save the port in L2 or L3 mode to take it out of a bond.'}))
            sys.exit(0)

        # ipv6/ipv6_nd are L3 keys this form does not show. As a bond member
        # the port would lose its vrf while the IPv6 address stays behind in
        # the default VRF, so it is refused instead of rewritten.
        # A port that already is a member of this bond and has nothing to
        # strip is not changed by the save, so it is let through.
        _cur_ifaces = host_data.get('interfaces')
        _cur = _cur_ifaces.get(interface_name) if hasattr(_cur_ifaces, 'get') else None
        _v6_keys = [k for k in ('ipv6', 'ipv6_nd') if hasattr(_cur, 'get') and _cur.get(k) is not None]
        _cur_bonds = host_data.get('bonds')
        _cur_bond = _cur_bonds.get(target_bond) if hasattr(_cur_bonds, 'get') else None
        _cur_members = _cur_bond.get('bond_members') if hasattr(_cur_bond, 'get') else None
        _stays_as_is = (_v6_keys and isinstance(_cur_members, list)
                        and interface_name in [str(_m) for _m in _cur_members]
                        and not any(k in _cur for k in ('sw_port_profile', 'ip', 'vrf')))
        if _v6_keys and not _stays_as_is:
            print(json.dumps({'success': False, 'error': f"{interface_name} has IPv6 settings ({', '.join(_v6_keys)}) that this form does not edit, so it cannot be saved as a bond member. Nothing was changed. Remove those keys in Fabric Editor first."}))
            sys.exit(0)

        if not isinstance(_cur_members, list) or interface_name not in [str(_m) for _m in _cur_members]:
            _why = _no_bond_member_reason(interface_name, host_data, _fabric)
            if _why:
                _refuse(f'{_why}, so it cannot be a member of bond {target_bond}')

        # Remove from every bond except the target (guarantees single membership,
        # covers previous_bond and any stale membership elsewhere)
        for _bn, _b in (host_data.get('bonds') or {}).items():
            if _bn == target_bond or not hasattr(_b, 'get'):
                continue
            _bm = _b.get('bond_members')
            if _bm and interface_name in _bm:
                _leave_bond(_b, interface_name)

        # Add to target bond
        if target_bond:
            _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'bonds')
            if target_bond not in host_data['bonds']:
                _name_err = _v_new_bond_name_error(target_bond, _with_inherited(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces', 'vrfs'))
                if _name_err:
                    print(json.dumps({'success': False, 'error': _name_err}))
                    sys.exit(0)
                _yaml_set(host_data['bonds'], target_bond, {})

            bond = host_data['bonds'][target_bond]
            if interface_name not in (bond.get('bond_members') or []):
                _yaml_set(bond, 'bond_members', list(bond.get('bond_members') or []) + [interface_name])

        # Update description on interface; a bond slave must not carry its own
        # L2/L3 config, so drop sw_port_profile/ip/vrf from its interface entry.
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces')
        if interface_name not in host_data['interfaces']:
            _yaml_set(host_data['interfaces'], interface_name, {})

        iface = _port_stanza(host_data['interfaces'], interface_name)
        for _k in ('sw_port_profile', 'ip', 'vrf'):
            if _k in iface:
                _yaml_del(iface, _k)
        _set_or_drop(iface, 'description', description)
        _keep_emptied(host_data['interfaces'], interface_name, iface)
            
    elif interface_type == 'l3':
        # L3 interface
        # First, remove from any previous bond
        previous_bond = data.get('previous_bond', '')
        if previous_bond:
            if 'bonds' in host_data and previous_bond in host_data['bonds']:
                old_bond = host_data['bonds'][previous_bond]
                if 'bond_members' in old_bond and interface_name in old_bond['bond_members']:
                    _leave_bond(old_bond, interface_name)
        
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces')
        if interface_name not in host_data['interfaces']:
            _yaml_set(host_data['interfaces'], interface_name, {})
        
        iface = _port_stanza(host_data['interfaces'], interface_name)

        # Switching to L3: drop any L2 switchport profile left over
        if 'sw_port_profile' in iface:
            _yaml_del(iface, 'sw_port_profile')

        # Update IP
        ip = data.get('ip', '')
        if ip:
            if _v_ip_interface(ip) is None:
                print(json.dumps({'success': False, 'error': f'Invalid IP: {ip}'}))
                sys.exit(0)
            _check_address(ip, data.get('vrf', ''), iface)
        _set_or_drop(iface, 'ip', ip)

        # Update VRF
        vrf = data.get('vrf', '')
        if vrf and not _v_name(vrf):
            print(json.dumps({'success': False, 'error': f'Invalid VRF name: {vrf}'}))
            sys.exit(0)
        _set_or_drop(iface, 'vrf', vrf)

        # Update description
        _set_or_drop(iface, 'description', description)
        _keep_emptied(host_data['interfaces'], interface_name, iface)

    elif interface_type == 'subif':
        # Subinterface - format: swp1.1001
        # First, remove from any previous bond
        previous_bond = data.get('previous_bond', '')
        if previous_bond:
            if 'bonds' in host_data and previous_bond in host_data['bonds']:
                old_bond = host_data['bonds'][previous_bond]
                if 'bond_members' in old_bond and interface_name in old_bond['bond_members']:
                    _leave_bond(old_bond, interface_name)
        
        if '.' in interface_name:
            parent_if, sub_id = interface_name.rsplit('.', 1)
            
            _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces')
            if parent_if not in host_data['interfaces']:
                _yaml_set(host_data['interfaces'], parent_if, {})
            _parent_port = _port_stanza(host_data['interfaces'], parent_if)
            # YAML keys subinterfaces as int (unquoted) or str; edit whichever
            # form exists so the update cannot land in a duplicate parallel key.
            # The first one is written with the key below, also for a
            # subinterfaces key that is written without a value.
            _first_sub = _parent_port.get('subinterfaces') is None
            _subs = {} if _first_sub else _yaml_own_copy(host_data, _parent_port, 'subinterfaces')
            sub_key = sub_id
            if sub_id not in _subs:
                try:
                    if int(sub_id) in _subs:
                        sub_key = int(sub_id)
                except ValueError:
                    pass
            if sub_key in _subs:
                # Create Subinterface posts create: true. An existing entry is
                # refused instead of overwritten: empty form fields would remove
                # its ip and vrf, and it may carry a Fabric Exit link.
                if data.get('create'):
                    print(json.dumps({'success': False, 'error': f'Subinterface {interface_name} already exists on {device}. Nothing was changed. To change it, open it from the interface list (Edit).'}))
                    sys.exit(0)
            else:
                # A new sub-interface is refused on a broken-out port (on the
                # switch it exists only as its sNN ports) and on a bond member.
                # One already stored there can still be edited and deleted.
                # 1x is the unsplit mode: the port stays whole and can be a
                # parent. A value with no count (disabled) gives no sNN ports
                # to point to.
                _p_breakout = _parent_port.get('breakout')
                _p_split = re.match('([0-9]+)x', str(_p_breakout)) if _p_breakout else None
                _p_count = int(_p_split.group(1)) if _p_split else 0
                if _p_breakout and _p_count != 1 and not re.fullmatch('.*s[0-9]+', parent_if):
                    if _p_count > 1:
                        print(json.dumps({'success': False, 'error': f'{parent_if} is broken out ({_p_breakout}): a sub-interface cannot be created on it. Use one of its ports ({parent_if}s0, {parent_if}s1, ...) as the parent.'}))
                    else:
                        print(json.dumps({'success': False, 'error': f'{parent_if} is set to breakout {_p_breakout}: a sub-interface cannot be created on it.'}))
                    sys.exit(0)
                _p_bonds = host_data.get('bonds')
                for _b_name, _b_cfg in (_p_bonds.items() if hasattr(_p_bonds, 'items') else []):
                    _b_members = (_b_cfg.get('bond_members') or []) if hasattr(_b_cfg, 'get') else []
                    if parent_if in [str(_m) for _m in _b_members]:
                        print(json.dumps({'success': False, 'error': f'{parent_if} is a member of bond {_b_name}: a sub-interface cannot be created on a bond member.'}))
                        sys.exit(0)
            # A sub-interface written without a value (1001:) loads as None.
            # Like such a port it is edited as an empty mapping, which goes
            # into the file once it holds a key.
            _bare_sub = sub_key in _subs and _subs[sub_key] is None
            subif = {} if _bare_sub or sub_key not in _subs else _yaml_own_copy(host_data, _subs, sub_key)

            # Update VLAN ID
            vlan_id = data.get('vlan_id', '')
            if vlan_id:
                _vlan = _v_int_range(vlan_id, 1, 4094)
                if _vlan is None:
                    print(json.dumps({'success': False, 'error': f'Invalid VLAN ID: {vlan_id} (must be 1-4094)'}))
                    sys.exit(0)
                subif['vlan'] = _vlan

            # Update IP
            ip = data.get('ip', '')
            if ip:
                if _v_ip_interface(ip) is None:
                    print(json.dumps({'success': False, 'error': f'Invalid IP: {ip}'}))
                    sys.exit(0)
                _check_address(ip, data.get('vrf', ''), subif)
                subif['ip'] = ip
            elif 'ip' in subif:
                _yaml_del(subif, 'ip')

            # Update VRF
            vrf = data.get('vrf', '')
            if vrf:
                if not _v_name(vrf):
                    print(json.dumps({'success': False, 'error': f'Invalid VRF name: {vrf}'}))
                    sys.exit(0)
                subif['vrf'] = vrf
            elif 'vrf' in subif:
                _yaml_del(subif, 'vrf')
            
            # The description belongs to the sub-interface itself (the role
            # renders subinterfaces[id].description); the parent port keeps
            # its own. Key absent = not submitted, empty = clear.
            # _yaml_set / _yaml_del: as the last key of the sub-interface it
            # carries the comments that follow the parent port in the file.
            if 'description' in data:
                if description:
                    _yaml_set(subif, 'description', description)
                elif 'description' in subif:
                    _yaml_del(subif, 'description')

            if _first_sub:
                _yaml_set(_parent_port, 'subinterfaces', {sub_key: subif})
            elif _bare_sub:
                _keep_emptied(_subs, sub_key, subif)
            else:
                _yaml_set(_subs, sub_key, subif)
                _keep_emptied(_subs, sub_key)
            _keep_emptied(host_data['interfaces'], parent_if, _parent_port)
        else:
            print(json.dumps({'success': False, 'error': 'Invalid subinterface format'}))
            sys.exit(0)
            
    elif interface_type == 'l2':
        # L2 interface
        # First, remove from any previous bond
        previous_bond = data.get('previous_bond', '')
        if previous_bond:
            if 'bonds' in host_data and previous_bond in host_data['bonds']:
                old_bond = host_data['bonds'][previous_bond]
                if 'bond_members' in old_bond and interface_name in old_bond['bond_members']:
                    _leave_bond(old_bond, interface_name)
        
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces')
        if interface_name not in host_data['interfaces']:
            _yaml_set(host_data['interfaces'], interface_name, {})
        
        iface = _port_stanza(host_data['interfaces'], interface_name)

        # ipv6/ipv6_nd are L3 keys no mode of this form shows. Saving the port
        # as L2 would strip its vrf and leave the IPv6 address behind in the
        # default VRF, so it is refused instead of rewritten.
        _v6_keys = [k for k in ('ipv6', 'ipv6_nd') if k in iface and iface[k] is not None]
        if _v6_keys:
            print(json.dumps({'success': False, 'error': f"{interface_name} has IPv6 settings ({', '.join(_v6_keys)}) that this form does not edit, so it cannot be saved as an L2 port. Nothing was changed. Edit it in L3 mode, or remove those keys in Fabric Editor first."}))
            sys.exit(0)

        # Switching to L2/access: drop any L3 addressing left over
        for _k in ('ip', 'vrf'):
            if _k in iface:
                _yaml_del(iface, _k)

        # Update profile. A port of the fabric takes none, by the rule of
        # Fabric Migration; one that has it already can lose it.
        profile = data.get('profile', '')
        if str(profile) != str(iface.get('sw_port_profile') or ''):
            if profile and interface_name in _fabric:
                _refuse(f'{interface_name} is a port of the fabric ({_fabric[interface_name]}) and cannot carry a VLAN profile')
            _note = _missing_vlan_note(f"{ansible_dir}/inventory", yaml, host_data, device, profile)
        _set_or_drop(iface, 'sw_port_profile', _nfa_yaml11_ref(yaml, 'sw_port_profiles', profile) if profile else None)

        # Update description
        _set_or_drop(iface, 'description', description)
        _keep_emptied(host_data['interfaces'], interface_name, iface)

    else:
        # Never map an unknown discriminator onto a destructive default
        # branch (the old default converted the port to L2, stripping ip/vrf)
        print(json.dumps({'success': False, 'error': f'Unknown interface_type: {interface_type}'}))
        sys.exit(0)

    if _behind:
        _yaml_tail_give(host_data[_section], _edited, _behind)

    # Write back. The generated file is read back first: one that no YAML
    # parser reads is refused and the host file stays as it is.
    _atomic_write_many(yaml, [(host_data, host_file)])
    
    print(json.dumps(dict({'success': True, 'message': f'{interface_type} {interface_name} updated'}, **({'warning': _note} if _note else {}))))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON
        ;;
    add-external-peer)
        # Add a new external BGP peer
        # Creates the subinterface and saves the peer in the device host_vars
        # (vrfs.<vrf>.bgp.peers), as a member of the fabric-exit peer group of
        # the BGP profile the VRF already uses. The VRF keeps its profile and
        # the shared bgp_profiles.yaml is only read.
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
import ipaddress
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))

try:
    device = data.get('device', '')
    vrf = data.get('vrf', '')
    interface = data.get('interface', '')  # e.g., swp1.1002
    vlan_id = data.get('vlan_id', '')
    local_ip = data.get('local_ip', '')
    remote_peer = data.get('remote_peer', '')
    weight = data.get('weight')
    policy_name = data.get('policy_name')
    policy_direction = data.get('policy_direction')
    soft_reconfiguration = data.get('soft_reconfiguration', False)

    if not all([device, vrf, interface, local_ip, remote_peer]):
        print(json.dumps({'success': False, 'error': 'Missing required fields'}))
        exit(0)

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
        print(json.dumps({'success': False, 'error': 'Invalid device name'}))
        exit(0)

    # Validate the optional peer fields written into host_vars
    if weight is not None:
        weight = _v_int_range(weight, 0, 65535)
        if weight is None:
            print(json.dumps({'success': False, 'error': 'Invalid weight (must be 0-65535)'}))
            exit(0)
    if policy_name and policy_direction:
        if not re.match(r'^[A-Za-z0-9_.:-]+$', str(policy_name)):
            print(json.dumps({'success': False, 'error': f'Invalid policy name: {policy_name}'}))
            exit(0)
        if policy_direction not in ('inbound', 'outbound'):
            print(json.dumps({'success': False, 'error': 'Invalid policy direction (inbound/outbound)'}))
            exit(0)

    # Validate remote_peer as a bare IP address. It is stored in its canonical
    # spelling, so one neighbor cannot be added twice under two spellings.
    try:
        remote_peer = str(ipaddress.ip_address(str(remote_peer)))
    except ValueError:
        print(json.dumps({'success': False, 'error': f'Invalid remote peer IP: {remote_peer}'}))
        exit(0)

    # Normalize local_ip: accept CIDR as-is, otherwise validate host and append /31
    if '/' in str(local_ip):
        try:
            ipaddress.ip_interface(str(local_ip))
        except ValueError:
            print(json.dumps({'success': False, 'error': f'Invalid local IP: {local_ip}'}))
            exit(0)
        local_ip_norm = str(local_ip)
    else:
        try:
            ipaddress.ip_address(str(local_ip))
        except ValueError:
            print(json.dumps({'success': False, 'error': f'Invalid local IP: {local_ip}'}))
            exit(0)
        local_ip_norm = f"{local_ip}/{127 if ':' in str(local_ip) else 31}"

    # Build the peer_config the same way update-external-peer does
    peer_config = {}
    if weight is not None:
        peer_config['weight'] = int(weight)
    if policy_name and policy_direction:
        peer_config['policy'] = {'name': policy_name, 'direction': policy_direction}
    if soft_reconfiguration:
        peer_config['soft_reconfiguration'] = True

    # Parse interface name
    if '.' in interface:
        parent_if, sub_id = interface.split('.', 1)
    else:
        print(json.dumps({'success': False, 'error': 'Invalid interface format, expected swpX.VLAN'}))
        exit(0)

    # Validate VLAN part up front - int(sub_id) is used after files are written
    # (subinterface VLAN must be 1-4094 or nv config apply rejects it)
    if not sub_id.isdigit() or not 1 <= int(sub_id) <= 4094:
        print(json.dumps({'success': False, 'error': 'Invalid interface format, expected swpX.VLAN (VLAN 1-4094)'}))
        exit(0)

    # Validate parent interface (becomes an interfaces YAML key rendered raw)
    if not re.match(r'^(swp|eth|bond)[0-9]+(s[0-9]+)?$', parent_if):
        print(json.dumps({'success': False, 'error': f'Invalid parent interface: {parent_if}'}))
        exit(0)

    # 1. Update host_vars - add subinterface
    host_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yaml')

    # Try .yml if .yaml doesn't exist
    if not os.path.exists(host_file):
        alt_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yml')
        if os.path.exists(alt_file):
            host_file = alt_file

    if not os.path.exists(host_file):
        print(json.dumps({'success': False, 'error': f'Device file not found: {device}.yaml'}))
        exit(0)
    
    with open(host_file, 'r') as f:
        host_data = yaml.load(f) or {}
    
    # Get VRF config
    vrfs = host_data.get('vrfs', {})
    if vrf not in vrfs:
        print(json.dumps({'success': False, 'error': f'VRF {vrf} not found on device'}))
        exit(0)
    
    vrf_config = vrfs[vrf]
    vrf_bgp = vrf_config.get('bgp') if hasattr(vrf_config, 'get') else None
    bgp_profile = vrf_bgp.get('bgp_profile', '') if hasattr(vrf_bgp, 'get') else ''
    if not bgp_profile:
        print(json.dumps({'success': False, 'error': f'No BGP profile configured for VRF {vrf}'}))
        exit(0)

    # Refuse to overwrite an existing subinterface: it may carry another VRF's
    # external link, and this check must run before any file is written below.
    _existing_ifaces = host_data.get('interfaces', {}) or {}
    _parent_cfg = _existing_ifaces.get(parent_if, {}) if hasattr(_existing_ifaces, 'get') else {}
    _existing_subs = _parent_cfg.get('subinterfaces', {}) if hasattr(_parent_cfg, 'get') else {}
    if _existing_subs and (int(sub_id) in _existing_subs or str(sub_id) in _existing_subs):
        print(json.dumps({'success': False, 'error': f'Subinterface {parent_if}.{sub_id} already exists on {device}'}))
        exit(0)

    # Load BGP profiles (read only: this action never writes bgp_profiles.yaml)
    bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')
    with open(bgp_profiles_file, 'r') as f:
        bgp_data = yaml.load(f) or {}
    
    profiles = bgp_data.get('bgp_profiles', {})
    if bgp_profile not in profiles:
        print(json.dumps({'success': False, 'error': f'BGP profile {bgp_profile} not found'}))
        exit(0)
    profile = profiles[bgp_profile]

    # The peer joins the fabric-exit peer group (fabric_exit: true or named
    # External) of the profile the VRF uses. Without one the request is
    # refused: pointing the VRF at another profile would drop everything its
    # profile carries (route imports, other peer groups, EVPN).
    external_pg_name = _exit_peer_group(profile)
    if external_pg_name is None:
        print(json.dumps({'success': False, 'error': f'BGP profile {bgp_profile} (VRF {vrf} on {device}) has no external peer group. Add a peer group named External to that profile, or set fabric_exit: true on the peer group that holds its external peers, then add the peer. Nothing was changed.'}))
        exit(0)

    # Host-level peers and the peers of every peer group of the profile render
    # into one neighbor mapping, so a VRF can hold each neighbor only once
    host_peers = vrf_bgp.get('peers')
    if _peer_listed(host_peers, remote_peer):
        print(json.dumps({'success': False, 'error': f'Peer {remote_peer} already exists in VRF {vrf} on {device}'}))
        exit(0)
    for _pg_name, _pg_config in profile['peer_groups'].items():
        if hasattr(_pg_config, 'get') and _peer_listed(_pg_config.get('peers'), remote_peer):
            print(json.dumps({'success': False, 'error': f'Peer {remote_peer} already exists in peer group {_pg_name} of BGP profile {bgp_profile}'}))
            exit(0)

    # A vrfs.<vrf>.bgp.peers key switches off the role's 10.254.0.0/16
    # neighbor auto-discovery for the VRF, so the first explicit peer would
    # remove every discovered neighbor
    if host_peers is None and _vrf_autodiscovery_active(host_data, vrf, profile):
        print(json.dumps({'success': False, 'error': f'VRF {vrf} on {device} takes its BGP neighbors from 10.254.0.0/16 auto-discovery, which an explicit peer would switch off. List those neighbors under vrfs.{vrf}.bgp.peers in host_vars first. Nothing was changed.'}))
        exit(0)

    _why = _link_peer_problem(local_ip_norm, remote_peer, local_ip, [profile['peer_groups'][external_pg_name]]) or _port_address_problem(
        host_data, _load_group_all(os.path.join(ansible_dir, 'inventory'), yaml, 'vlan_profiles.yaml', 'vlan_profiles'), interface, local_ip_norm, vrf)
    if _why:
        print(json.dumps({'success': False, 'error': _why + '. Nothing was changed.'}))
        exit(0)

    # Create subinterface
    _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces')

    # Add subinterface
    _new_sub = {
        'ip': local_ip_norm,
        'vlan': int(sub_id),
        'vrf': vrf
    }
    # _yaml_set: the comment lines that introduce the next port stay in front of it
    _port = host_data['interfaces'].get(parent_if)
    if _port is not None:
        _port = _yaml_own_copy(host_data, host_data['interfaces'], parent_if, 'subinterfaces')
    if _port is None:
        # A port that is not in the file, or one written without a value (swp30:)
        _yaml_set(host_data['interfaces'], parent_if, dict({} if parent_if in host_data['interfaces'] else {'description': 'External BGP'},
                                                           subinterfaces={int(sub_id): _new_sub}))
    elif _port.get('subinterfaces') is None:
        # Also for a subinterfaces key that is written without a value
        _yaml_set(_port, 'subinterfaces', {int(sub_id): _new_sub})
    else:
        _yaml_set(_port['subinterfaces'], int(sub_id), _new_sub)

    # Save the peer on this device only. peer_group is always written:
    # without it the role attaches the peer to the first static peer group of
    # the profile, which need not be the fabric-exit group.
    new_peer = {'peer_group': external_pg_name}
    new_peer.update(peer_config)
    vrf_bgp = _yaml_own_copy(host_data, vrfs, vrf, 'bgp', 'peers')['bgp']
    host_peers = vrf_bgp.get('peers')
    if isinstance(host_peers, list):
        # Promote to dict form so the peer settings can be stored
        host_peers = {str(p): {} for p in host_peers}
    elif not hasattr(host_peers, 'get'):
        host_peers = {}
    # _yaml_set keeps the comment lines that follow the peers behind them
    if host_peers is vrf_bgp.get('peers'):
        _yaml_set(host_peers, remote_peer, new_peer)
    else:
        host_peers[remote_peer] = new_peer
        _yaml_set(vrf_bgp, 'peers', host_peers)

    # The subinterface and the peer live in the same file: one atomic write
    _atomic_write_many(yaml, [(host_data, host_file)])

    print(json.dumps({
        'success': True, 
        'message': f'Added external peer {remote_peer} on {device} ({interface})',
        'bgp_profile': bgp_profile,
        'peer_group': external_pg_name,
        'profile_created': False
    }))

except Exception as e:
    import traceback
    print(json.dumps({'success': False, 'error': str(e), 'trace': traceback.format_exc()}))
PYTHON
        ;;
    delete-external-peer)
        # Delete an external BGP peer
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))

try:
    device = data.get('device', '')
    vrf = data.get('vrf', '')
    interface = data.get('interface', '')  # e.g., swp1.1002
    remote_peer = data.get('remote_peer', '')

    if not all([device, vrf, remote_peer]):
        print(json.dumps({'success': False, 'error': 'Missing required fields'}))
        sys.exit(0)

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
        print(json.dumps({'success': False, 'error': 'Invalid device name'}))
        sys.exit(0)

    # 1. Update host_vars (in memory) - remove subinterface if specified.
    # All mutations are staged and committed together at the end so a failure
    # in the BGP profile phase cannot leave the subinterface removal applied.
    host_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yaml')

    # Try .yml if .yaml doesn't exist
    if not os.path.exists(host_file):
        alt_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yml')
        if os.path.exists(alt_file):
            host_file = alt_file

    subif_removed = False
    host_data = None
    _host_dirty = False

    if os.path.exists(host_file):
        _taken = _not_the_file_of_ansible(os.path.join(ansible_dir, 'inventory'), device, f'the peer {remote_peer}', 'Remove')
        if _taken:
            print(json.dumps({'success': False, 'error': _taken + '. Nothing was changed'}))
            sys.exit(0)
        with open(host_file, 'r') as f:
            host_data = yaml.load(f) or {}
    else:
        print(json.dumps({'success': False, 'error': f'Host vars file not found for device {device}'}))
        sys.exit(0)

    if host_data is not None and interface and '.' in interface:
        parent_if, sub_id = interface.split('.', 1)

        # Remove subinterface
        if 'interfaces' in host_data and parent_if in host_data['interfaces']:
            # A port written without a value (swp30:) holds no sub-interface
            _port = _yaml_own_copy(host_data, host_data['interfaces'], parent_if, 'subinterfaces')
            subifs = _port.get('subinterfaces') if hasattr(_port, 'get') else None
            if not hasattr(subifs, 'get'):
                subifs = {}
            
            # Try both int and string keys
            _sub_key = None
            if int(sub_id) in subifs:
                _sub_key = int(sub_id)
            elif sub_id in subifs:
                _sub_key = sub_id
            if _sub_key is not None:
                # Ownership guard (shared with update-external-peer): never
                # delete a subinterface that belongs to another VRF, even if
                # a stale UI row or crafted POST names it.
                _sub_cfg = subifs.get(_sub_key)
                if not _subif_owned_by_vrf(_sub_cfg, vrf):
                    _owner = _sub_cfg.get('vrf', 'default') if hasattr(_sub_cfg, 'get') else 'unknown'
                    print(json.dumps({'success': False, 'error': f'Subinterface {interface} belongs to VRF {_owner}, not {vrf}; refusing to delete it'}))
                    sys.exit(0)
                # The sub-interface goes and its port stays, as with
                # delete-subinterface: the port was in the file before the
                # peer (add-external-peer gives a port it creates a
                # description, so one without any other key is hand-written
                # or was written without a value), and the role renders it
                # as a plain port. Removed with the last sub-interface, it
                # left the generated config together with the comment lines
                # that follow it, which introduce the next port.
                # _yaml_del / _yaml_del_in / _yaml_keep leave those lines in
                # the file, behind what is left.
                if len(subifs) > 1:
                    _yaml_drop(_port, 'subinterfaces', [_sub_key])
                elif len(_port) > 1:
                    # The emptied subinterfaces key goes
                    _yaml_del_in(_port, 'subinterfaces', _sub_key)
                    del _port['subinterfaces']
                else:
                    # Nothing else in the port: it stays as an empty mapping
                    _yaml_keep(host_data['interfaces'], parent_if, [])
                subif_removed = True

        if subif_removed:
            _host_dirty = True

    # 2. Get BGP profile from VRF config (same in-memory host_data)
    bgp_profile = ''
    if host_data is not None:
        vrfs = host_data.get('vrfs', {})
        if vrf in vrfs:
            bgp_profile = vrfs[vrf].get('bgp', {}).get('bgp_profile', '')

    # 3. Remove the peer where it is defined: this device's host_vars
    # (vrfs.<vrf>.bgp.peers) first, else the fabric-exit group of the profile
    peer_removed = False
    profile_deleted = False
    _bgp_dirty = False
    _shared_names = []
    profiles = {}

    if bgp_profile:
        bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')
        
        with open(bgp_profiles_file, 'r') as f:
            bgp_data = yaml.load(f) or {}
        
        profiles = bgp_data.get('bgp_profiles', {})

    _vrfs = host_data.get('vrfs')
    _vrf_cfg = _vrfs.get(vrf) if hasattr(_vrfs, 'get') else None
    _vrf_bgp = _vrf_cfg.get('bgp') if hasattr(_vrf_cfg, 'get') else None
    _host_peers = _vrf_bgp.get('peers') if hasattr(_vrf_bgp, 'get') else None
    _host_key = _peer_key(_host_peers, remote_peer)
    if _host_key is not None:
        _vrf_bgp = _yaml_own_copy(host_data, _vrfs, vrf, 'bgp', 'peers')['bgp']
        _host_peers = _vrf_bgp['peers']
        _left = [_k for _k in _host_peers if _k != _host_key]
        # An emptied peers key is dropped, unless the role would then turn
        # its 10.254.0.0/16 neighbor auto-discovery back on for this VRF:
        # deleting a peer must not add neighbors
        _drop_key = not _left and not _vrf_autodiscovery_active(host_data, vrf, profiles.get(bgp_profile) if hasattr(profiles, 'get') else None)
        # A comment on the key line of a list whose entries start at the
        # column of the key (where ruamel writes them) leaves an empty list
        # of lines on the key, and an emptied list that stays is then
        # written without the line break after it
        _slots = _vrf_bgp.ca.items.get('peers')
        if _slots and len(_slots) > 3 and _slots[3] == []:
            _slots[3] = None
        # The comment lines that follow the peers stay in the file: behind
        # what is left of the peers, or behind the key in front of a peers
        # key that goes. _yaml_keep is told which, so they are moved once
        _yaml_drop(_vrf_bgp, 'peers', [_host_key], _drop_key)
        peer_removed = True
        _host_dirty = True

    if bgp_profile and not peer_removed:
        if bgp_profile in profiles:
            profile = profiles[bgp_profile]
            peer_groups = profile.get('peer_groups', {})
            
            # Find the peer group containing this peer (fabric_exit or 'External')
            _found_pg_name = None
            for _pg_name, _pg_config in peer_groups.items():
                if not (_pg_config.get('fabric_exit', False) or _pg_name == 'External'):
                    continue
                _pg_peers = _pg_config.get('peers', {})
                if isinstance(_pg_peers, dict) and remote_peer in _pg_peers:
                    _found_pg_name = _pg_name
                    break
                elif isinstance(_pg_peers, list) and remote_peer in _pg_peers:
                    _found_pg_name = _pg_name
                    break
            
            if _found_pg_name:
                # The entry belongs to the profile: every other device/VRF
                # on that profile loses the neighbor too, so the caller has
                # to confirm each of them by name (confirmed_shared). The
                # list a page holds can miss one (a group_vars file, a
                # host_vars file its loader cannot read, a user added after
                # it loaded): shared_with names them all for the next request.
                _shared_names = _bgp_profile_other_users(os.path.join(ansible_dir, 'inventory'), yaml, bgp_profile, device, vrf)
                _confirmed = data.get('confirmed_shared')
                _confirmed = [str(_n) for _n in _confirmed] if isinstance(_confirmed, list) else []
                _unnamed = [_n for _n in _shared_names if _n not in _confirmed]
                if _unnamed:
                    print(json.dumps({'success': False, 'shared': True, 'shared_with': _shared_names, 'error': f'Peer {remote_peer} is defined in BGP profile {bgp_profile} (peer group {_found_pg_name}), which is also used by: ' + ', '.join(_shared_names) + '. Deleting it removes the neighbor from all of them.' + (' Not named when this was confirmed: ' + ', '.join(_unnamed) + '.' if _confirmed else '') + ' Nothing was changed.'}))
                    sys.exit(0)

                external_pg = peer_groups[_found_pg_name]
                peers = external_pg.get('peers', {})
                
                # The emptied key stays: the role gives the 10.254.0.0/16
                # neighbors it discovers to a peer group without a peers key.
                # _yaml_keep leaves the comment lines that follow the peers,
                # which introduce the next peer group, behind them
                if remote_peer in peers:
                    # As for the peers of the VRF above: a comment on the
                    # key line of a list of peers
                    _slots = external_pg.ca.items.get('peers')
                    if _slots and len(_slots) > 3 and _slots[3] == []:
                        _slots[3] = None
                    _yaml_drop(external_pg, 'peers', [remote_peer])
                    peers = external_pg['peers']
                    peer_removed = True
                
                # Check if no peers left and profile is OVERLAY_BORDER_XX
                remaining_peers = len(peers) if isinstance(peers, (list, dict)) else 0
                is_border_profile = bgp_profile.startswith('OVERLAY_BORDER_')
                
                if peer_removed and remaining_peers == 0 and is_border_profile:
                    # bgp_profiles are shared across devices/VRFs: only delete
                    # the empty border profile when no other device/VRF (host_vars
                    # or group_vars) still references it, and only repoint to a
                    # fallback profile that actually exists.
                    _other_refs = [_r for _r in _scan_bgp_profile_refs(os.path.join(ansible_dir, 'inventory'), yaml, bgp_profile)
                                   if not (_r.get('device') == device and _r.get('vrf') == vrf)]
                    # The peers of the VRF itself (vrfs.<vrf>.bgp.peers) are
                    # members of the peer groups of this profile, and the role
                    # refuses a peer whose group the profile of its VRF does
                    # not have: while the VRF holds one, profile and VRF stay.
                    # The VRF names peer groups of its profile in two more
                    # keys, which the role refuses in the same way:
                    # peer_group_overrides and dynamic-neighbor listen ranges
                    _dyn = _vrf_bgp.get('dynamic_neighbor')
                    _names_groups = (_host_peers or _vrf_bgp.get('peer_group_overrides')
                                     or (hasattr(_dyn, 'get') and _dyn.get('listen_range')))
                    # Another peer group of the profile that still has peers:
                    # the profile is not empty, and deleting it would take
                    # those neighbors from the VRF without a word
                    _other_group_peers = any(
                        _n != _found_pg_name and hasattr(_g, 'get') and _g.get('peers')
                        for _n, _g in peer_groups.items())
                    if not _other_refs and 'OVERLAY_LEAF' in profiles and not _names_groups and not _other_group_peers:
                        # Delete the empty OVERLAY_BORDER_XX profile. The
                        # comment lines that follow it introduce the next
                        # profile: _yaml_del leaves them in the file
                        _yaml_del(profiles, bgp_profile)
                        profile_deleted = True

                        # Update VRF to use OVERLAY_LEAF instead (same
                        # in-memory host_data, committed below)
                        if host_data is not None and vrf in host_data.get('vrfs', {}):
                            vrf_config = _yaml_own_copy(host_data, host_data['vrfs'], vrf, 'bgp')
                            if 'bgp' in vrf_config:
                                vrf_config['bgp']['bgp_profile'] = 'OVERLAY_LEAF'
                            _host_dirty = True

                # Save bgp_profiles (with or without deleted profile)
                _bgp_dirty = True

    # Two-phase commit: stage every modified file first, rename only after
    # all dumps succeeded (dependent bgp_profiles.yaml goes last)
    _writes = []
    if _host_dirty and host_data is not None:
        _writes.append((host_data, host_file))
    if _bgp_dirty:
        _writes.append((bgp_data, bgp_profiles_file))
    if _writes:
        _atomic_write_many(yaml, _writes)

    # A complete no-op (typoed device, already-deleted peer, VRF without a
    # profile) is an error unless the caller explicitly opts into
    # idempotent semantics.
    if not peer_removed and not subif_removed and not data.get('idempotent'):
        print(json.dumps({
            'success': False,
            'error': f'External peer {remote_peer} not found on {device}: no matching subinterface or BGP peer entry; nothing was deleted',
            'subinterface_removed': subif_removed,
            'peer_removed': peer_removed,
            'profile_deleted': profile_deleted
        }))
        sys.exit(0)

    _deleted_from = device
    if _shared_names:
        _deleted_from = f'BGP profile {bgp_profile} (' + ', '.join(sorted([f'{device}/{vrf}'] + _shared_names)) + ')'
    print(json.dumps({
        'success': True,
        'message': f'Deleted external peer {remote_peer} from {_deleted_from}',
        'subinterface_removed': subif_removed,
        'peer_removed': peer_removed,
        'profile_deleted': profile_deleted
    }))

except Exception as e:
    import traceback
    print(json.dumps({'success': False, 'error': str(e), 'trace': traceback.format_exc()}))
PYTHON
        ;;
    update-external-peer)
        # Update an existing external BGP peer
        acquire_lock
        read_post_body
        export POST_DATA
        python3 << PYTHON
$NFA_MODE_FLOOR_DEF
$NFA_ATOMIC_WRITE_DEF
$NFA_VALIDATORS_DEF
$NFA_REF_SCAN_DEF
import json
import re
import ipaddress
from ruamel.yaml import YAML
yaml = YAML()
yaml.preserve_quotes = True
_nfa_yaml11_guard(yaml)
import tempfile
import shutil
import os
import sys

try:
    data = json.loads(os.environ.get('POST_DATA') or '{}')
except:
    data = {}

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))

try:
    device = data.get('device', '')
    vrf = data.get('vrf', '')
    original_peer = data.get('original_peer', '')
    interface = data.get('interface', '')  # e.g., swp1.1002, or 'lo', or bare 'swp5'
    original_interface = data.get('original_interface', '')  # previous swpX.VLAN when the interface field was edited
    local_ip = data.get('local_ip', '')
    remote_peer = data.get('remote_peer', '')
    weight = data.get('weight')  # Can be None or int
    policy_name = data.get('policy_name')  # Can be None or string
    policy_direction = data.get('policy_direction')  # Can be None or 'inbound'/'outbound'
    soft_reconfiguration = data.get('soft_reconfiguration', False)  # Boolean
    bfd_enabled = data.get('bfd_enabled')  # tri-state: absent = leave group setting unchanged

    # interface and local_ip only describe a swpX.VLAN subinterface to
    # rewrite. A peer reached over an SVI or another interface this action
    # does not manage stays editable; its interface and address do not change.
    interface = str(interface or '')
    if not all([device, vrf, remote_peer]) or ('.' in interface and interface != 'lo' and not local_ip):
        print(json.dumps({'success': False, 'error': 'Missing required fields'}))
        sys.exit(0)

    if not re.match(r'^[A-Za-z0-9_.-]+$', str(device)):
        print(json.dumps({'success': False, 'error': 'Invalid device name'}))
        sys.exit(0)

    # Validate the optional peer fields written into bgp_profiles.yaml
    if weight is not None:
        weight = _v_int_range(weight, 0, 65535)
        if weight is None:
            print(json.dumps({'success': False, 'error': 'Invalid weight (must be 0-65535)'}))
            sys.exit(0)
    if policy_name and policy_direction:
        if not re.match(r'^[A-Za-z0-9_.:-]+$', str(policy_name)):
            print(json.dumps({'success': False, 'error': f'Invalid policy name: {policy_name}'}))
            sys.exit(0)
        if policy_direction not in ('inbound', 'outbound'):
            print(json.dumps({'success': False, 'error': 'Invalid policy direction (inbound/outbound)'}))
            sys.exit(0)

    # Validate remote_peer as a bare IP address
    try:
        ipaddress.ip_address(str(remote_peer))
    except ValueError:
        print(json.dumps({'success': False, 'error': f'Invalid remote peer IP: {remote_peer}'}))
        sys.exit(0)

    # Normalize local_ip consistently with add-external-peer (append /31 when no prefix)
    local_ip_norm = ''
    if not local_ip:
        pass
    elif '/' in str(local_ip):
        try:
            ipaddress.ip_interface(str(local_ip))
        except ValueError:
            print(json.dumps({'success': False, 'error': f'Invalid local IP: {local_ip}'}))
            sys.exit(0)
        local_ip_norm = str(local_ip)
    else:
        try:
            ipaddress.ip_address(str(local_ip))
        except ValueError:
            print(json.dumps({'success': False, 'error': f'Invalid local IP: {local_ip}'}))
            sys.exit(0)
        local_ip_norm = f"{local_ip}/{127 if ':' in str(local_ip) else 31}"

    # Subinterface rewrite only applies to swpX.VLAN peers. lo/multihop and bare
    # direct-interface peers have no subinterface to rewrite.
    is_subif = ('.' in interface) and interface != 'lo'
    parent_if = sub_id = None
    if is_subif:
        parent_if, sub_id = interface.split('.', 1)
        if not sub_id.isdigit() or not 1 <= int(sub_id) <= 4094:
            print(json.dumps({'success': False, 'error': 'Invalid interface format, expected swpX.VLAN (VLAN 1-4094)'}))
            sys.exit(0)
        # Validate parent interface (becomes an interfaces YAML key rendered raw)
        if not re.match(r'^(swp|eth|bond)[0-9]+(s[0-9]+)?$', parent_if):
            print(json.dumps({'success': False, 'error': f'Invalid parent interface: {parent_if}'}))
            sys.exit(0)

    # 1. Update host_vars - update subinterface
    host_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yaml')

    # Try .yml if .yaml doesn't exist
    if not os.path.exists(host_file):
        alt_file = os.path.join(ansible_dir, 'inventory', 'host_vars', f'{device}.yml')
        if os.path.exists(alt_file):
            host_file = alt_file

    if not os.path.exists(host_file):
        print(json.dumps({'success': False, 'error': f'Device file not found: {device}.yaml'}))
        sys.exit(0)

    with open(host_file, 'r') as f:
        host_data = yaml.load(f) or {}

    # Get VRF's BGP profile
    vrfs = host_data.get('vrfs', {})
    if vrf not in vrfs:
        print(json.dumps({'success': False, 'error': f'VRF {vrf} not found on device'}))
        sys.exit(0)

    bgp_profile = vrfs[vrf].get('bgp', {}).get('bgp_profile', '')
    if not bgp_profile:
        print(json.dumps({'success': False, 'error': f'No BGP profile configured for VRF {vrf}'}))
        sys.exit(0)

    if is_subif:
        # Ownership guard (same rule as add-external-peer): only overwrite a
        # subinterface that is absent or already belongs to this VRF - it may
        # carry another VRF's external link.
        _ifaces = host_data.get('interfaces', {}) or {}
        _pcfg = _yaml_own_copy(host_data, _ifaces, parent_if, 'subinterfaces', int(sub_id)) if hasattr(_ifaces, 'get') and parent_if in _ifaces else {}
        _subs = _pcfg.get('subinterfaces', {}) if hasattr(_pcfg, 'get') else {}
        _cur = None
        if hasattr(_subs, 'get'):
            _cur = _subs.get(int(sub_id))
            if _cur is None:
                _cur = _subs.get(str(sub_id))
        if _cur is not None and (not hasattr(_cur, 'get') or not _subif_owned_by_vrf(_cur, vrf)):
            _owner = _cur.get('vrf', 'default') if hasattr(_cur, 'get') else 'unknown'
            print(json.dumps({'success': False, 'error': f'Subinterface {interface} already belongs to VRF {_owner}; refusing to overwrite it'}))
            sys.exit(0)

        # A bare local_ip (the UI strips the prefix for display) must not
        # shrink an existing non-/31 subnet: keep the current subinterface's
        # prefix length; the /31 default only applies when there is no
        # existing entry (same semantics as add-external-peer)
        if '/' not in str(local_ip) and hasattr(_cur, 'get'):
            _cur_ip = str(_cur.get('ip', '') or '')
            if '/' in _cur_ip:
                _cand = f"{local_ip}/{_cur_ip.rsplit('/', 1)[1]}"
                try:
                    ipaddress.ip_interface(_cand)
                    local_ip_norm = _cand
                except ValueError:
                    pass

        # When the interface field changed, drop the old subinterface in the
        # same write so no stale L3 config (and its IP) is left behind.
        _moved = None
        if original_interface and original_interface != interface and '.' in original_interface and original_interface != 'lo':
            _old_parent, _old_sub = original_interface.split('.', 1)
            _old_pcfg = _yaml_own_copy(host_data, _ifaces, _old_parent, 'subinterfaces') if hasattr(_ifaces, 'get') and _old_parent in _ifaces else None
            _old_subs = _old_pcfg.get('subinterfaces') if hasattr(_old_pcfg, 'get') else None
            if hasattr(_old_subs, 'get'):
                _old_key = None
                if _old_sub.isdigit() and int(_old_sub) in _old_subs:
                    _old_key = int(_old_sub)
                elif _old_sub in _old_subs:
                    _old_key = _old_sub
                # Only remove the old subinterface if it belongs to this VRF
                if _old_key is not None and _subif_owned_by_vrf(_old_subs.get(_old_key), vrf):
                    # The sub-interface leaves and its port stays, as in
                    # delete-external-peer. A plain pop left a port that held
                    # nothing else as an emptied block: with a comment on its
                    # line ruamel writes that at column 0 and the move was
                    # refused as unreadable. _yaml_del / _yaml_del_in /
                    # _yaml_keep also leave the lines that follow the port
                    # in front of the next one.
                    _moved = _old_subs[_old_key]
                    if len(_old_subs) > 1:
                        _yaml_drop(_old_pcfg, 'subinterfaces', [_old_key])
                    elif len(_old_pcfg) > 1:
                        _yaml_del_in(_old_pcfg, 'subinterfaces', _old_key)
                        del _old_pcfg['subinterfaces']
                    else:
                        _yaml_keep(_ifaces, _old_parent, [])

        # Only what this save changes: a link that is written another way stays editable
        _stored = _cur if hasattr(_cur, 'get') else _moved if hasattr(_moved, 'get') else {}
        _new_ip = str(_stored.get('ip') or '') != local_ip_norm
        _why = None
        if _new_ip or _peer_canon(remote_peer) != _peer_canon(original_peer or remote_peer):
            _profile = _load_group_all(os.path.join(ansible_dir, 'inventory'), yaml, 'bgp_profiles.yaml', 'bgp_profiles').get(bgp_profile)
            _groups = _profile.get('peer_groups') if hasattr(_profile, 'get') else None
            _why = _link_peer_problem(local_ip_norm, remote_peer, local_ip, _groups.values() if hasattr(_groups, 'values') else [])
        if _new_ip and not _why:
            _why = _port_address_problem(host_data, _load_group_all(os.path.join(ansible_dir, 'inventory'), yaml, 'vlan_profiles.yaml', 'vlan_profiles'),
                                         interface, local_ip_norm, vrf)
        if _why:
            print(json.dumps({'success': False, 'error': _why + '. Nothing was changed.'}))
            sys.exit(0)

        # Update subinterface
        _new_host_mapping(os.path.join(ansible_dir, 'inventory'), device, host_data, 'interfaces')

        if parent_if not in host_data['interfaces']:
            _yaml_set(host_data['interfaces'], parent_if, {'description': 'External BGP'})

        # A port written without a value (swp30:) gets its mapping with the
        # sub-interface below
        _bare_parent = host_data['interfaces'][parent_if] is None

        # Update subinterface config (staged; committed together with the
        # peer update below so an error in the BGP phase - e.g. peer not
        # found - cannot leave a half-applied subinterface edit).
        # The subinterface may be hand-written: the keys this page does not
        # manage (description, ipv6) are rendered by the role, so they stay.
        if hasattr(_cur, 'get'):
            # It exists and belongs to this VRF (guard above): its address is
            # the only thing this dialog can change
            _cur['ip'] = local_ip_norm
        else:
            # New, or moved here from the previous port with its other keys
            _sub = _moved if hasattr(_moved, 'get') else {}
            _sub.update({'ip': local_ip_norm, 'vlan': int(sub_id), 'vrf': vrf})
            # _yaml_set: the lines that follow the port in the file stay
            # behind its new key
            if _bare_parent:
                _yaml_set(host_data['interfaces'], parent_if, {'subinterfaces': {int(sub_id): _sub}})
            elif host_data['interfaces'][parent_if].get('subinterfaces') is None:
                _yaml_set(host_data['interfaces'][parent_if], 'subinterfaces', {int(sub_id): _sub})
            else:
                _yaml_set(host_data['interfaces'][parent_if]['subinterfaces'], int(sub_id), _sub)

    # 2. Update BGP profile - update peer in External group
    bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')
    
    with open(bgp_profiles_file, 'r') as f:
        bgp_data = yaml.load(f) or {}
    
    profiles = bgp_data.get('bgp_profiles', {})
    
    if bgp_profile not in profiles:
        print(json.dumps({'success': False, 'error': f'BGP profile {bgp_profile} not found'}))
        sys.exit(0)
    
    profile = profiles[bgp_profile]
    peer_groups = profile.get('peer_groups', {})
    
    _search_ip = original_peer if original_peer else remote_peer
    _vrf_bgp = vrfs[vrf].get('bgp')
    _host_peers = _vrf_bgp.get('peers') if hasattr(_vrf_bgp, 'get') else None

    # Addresses are compared by value: another spelling of an IPv6 address is
    # the same neighbor. The entry keeps its stored key unless the address
    # really changes; a new address is stored in its canonical spelling.
    _host_key = _peer_key(_host_peers, _search_ip)
    if _host_key is not None:
        _search_ip = _host_key
        _vrf_bgp = _yaml_own_copy(host_data, vrfs, vrf, 'bgp', 'peers', _host_key)['bgp']
        _host_peers = _vrf_bgp['peers']
    remote_peer = _search_ip if _peer_canon(remote_peer) == _peer_canon(_search_ip) else _peer_canon(remote_peer)

    # Host-level peers and the peers of every peer group of the profile render
    # into one neighbor mapping: a changed peer IP must not land on a neighbor
    # this VRF already has
    if remote_peer != _search_ip:
        _taken = _peer_listed(_host_peers, remote_peer)
        for _pg_name, _pg_config in peer_groups.items():
            if hasattr(_pg_config, 'get') and _peer_listed(_pg_config.get('peers'), remote_peer):
                _taken = True
        if _taken:
            print(json.dumps({'success': False, 'error': f'Peer {remote_peer} already exists in VRF {vrf} on {device}'}))
            sys.exit(0)

    def _bfd_profile_guard(_g_name, _g_cfg):
        # A peer group with bfd.profile has BFD on whatever enable_bfd says
        # (the role renders bfd.profile first). True = enable_bfd of this
        # group is not written; a request to switch BFD off is refused.
        _g_bfd = _g_cfg.get('bfd') if hasattr(_g_cfg, 'get') else None
        _g_profile = _g_bfd.get('profile') if hasattr(_g_bfd, 'get') else None
        if _g_profile is None:
            return False
        if 'bfd_enabled' in data and not bfd_enabled:
            print(json.dumps({'success': False, 'error': f'Peer group {_g_name} gets BFD from bfd.profile "{_g_profile}", which this page cannot switch off. Remove the bfd block of the peer group in bgp_profiles.yaml to disable BFD. Nothing was changed.'}))
            sys.exit(0)
        return True

    def _bfd_stored(_g_cfg):
        # enable_bfd of a peer group as Ansible and the list read it. ruamel
        # loads YAML 1.2 here, where a plain no/off is text and so true for
        # bool(). A quoted "no" is text for Ansible as well.
        _g_val = _g_cfg.get('enable_bfd', False)
        return bool(_g_val) and not (type(_g_val) is str and _g_val in ('no', 'No', 'NO', 'off', 'Off', 'OFF'))

    _host_level = _host_key is not None
    _bgp_dirty = not _host_level
    if _host_level:
        # The peer is defined on this device (vrfs.<vrf>.bgp.peers): only its
        # host_vars entry is edited
        if isinstance(_host_peers, list):
            _host_peers = {str(p): {} for p in _host_peers}
            _vrf_bgp['peers'] = _host_peers
        peers = _host_peers

        # BFD is a setting of the peer group in the shared profile, so
        # bgp_profiles.yaml is written only when the request changes it
        _host_node = peers[_search_ip]
        _pg_name = (_host_node.get('peer_group') if hasattr(_host_node, 'get') else None) or _exit_peer_group(profile)
        _pg_config = peer_groups.get(_pg_name) if _pg_name is not None else None
        _bfd_fixed = _bfd_profile_guard(_pg_name, _pg_config)
        if 'bfd_enabled' in data and not _bfd_fixed and hasattr(_pg_config, 'get') and _bfd_stored(_pg_config) != bool(bfd_enabled):
            # _yaml_set: a new key stays in front of the comment lines that
            # introduce the next peer group
            _yaml_set(_pg_config, 'enable_bfd', bool(bfd_enabled))
            _bgp_dirty = True
    else:
        # Find the peer group containing this peer (fabric_exit or 'External')
        _found_pg_name = None
        for _pg_name, _pg_config in peer_groups.items():
            if not (_pg_config.get('fabric_exit', False) or _pg_name == 'External'):
                continue
            _pg_peers = _pg_config.get('peers', {})
            if isinstance(_pg_peers, dict) and _search_ip in _pg_peers:
                _found_pg_name = _pg_name
                break
            elif isinstance(_pg_peers, list) and _search_ip in _pg_peers:
                _found_pg_name = _pg_name
                break

        if not _found_pg_name:
            print(json.dumps({'success': False, 'error': f'Peer {_search_ip} not found in any fabric_exit peer group of profile {bgp_profile}'}))
            sys.exit(0)

        # Refused before the confirmation below, so nobody confirms a save
        # that cannot be made
        _bfd_fixed = _bfd_profile_guard(_found_pg_name, peer_groups[_found_pg_name])

        # The entry belongs to the profile: the edit reaches every other
        # device/VRF on that profile too, so the caller has to confirm each
        # of them by name (confirmed_shared). The list a page holds can miss
        # one: shared_with names them all for the next request.
        _shared_names = _bgp_profile_other_users(os.path.join(ansible_dir, 'inventory'), yaml, bgp_profile, device, vrf)
        _confirmed = data.get('confirmed_shared')
        _confirmed = [str(_n) for _n in _confirmed] if isinstance(_confirmed, list) else []
        _unnamed = [_n for _n in _shared_names if _n not in _confirmed]
        if _unnamed:
            print(json.dumps({'success': False, 'shared': True, 'shared_with': _shared_names, 'error': f'Peer {_search_ip} is defined in BGP profile {bgp_profile} (peer group {_found_pg_name}), which is also used by: ' + ', '.join(_shared_names) + '. Saving changes the neighbor on all of them.' + (' Not named when this was confirmed: ' + ', '.join(_unnamed) + '.' if _confirmed else '') + ' Nothing was changed.'}))
            sys.exit(0)

        external_pg = peer_groups[_found_pg_name]

        # enable_bfd is group-level in a shared bgp_profiles.yaml and is
        # written only when the request changes it. The dialog preselects
        # the state of the group, so a save that did not touch BFD leaves the
        # keys of the group alone, as does a caller that omits bfd_enabled.
        if 'bfd_enabled' in data and not _bfd_fixed and _bfd_stored(external_pg) != bool(bfd_enabled):
            _yaml_set(external_pg, 'enable_bfd', bool(bfd_enabled))

        # Update peer
        peers = external_pg.get('peers', {})

        if isinstance(peers, list):
            # Convert list format to dict format for weight support
            peers = {str(p): {} for p in peers}
            external_pg['peers'] = peers

    # Preserve the existing peer node (description and any unknown keys) across the edit
    _prev = peers[_search_ip] if _search_ip in peers and hasattr(peers[_search_ip], 'items') else None

    # Handle peer IP change
    if _search_ip != remote_peer and _search_ip in peers:
        del peers[_search_ip]

    # Start from the existing config so description/unknown keys survive
    peer_config = _prev if hasattr(_prev, 'items') else {}

    # Set/update the modal-controlled fields (weight, policy, soft_reconfiguration)
    if weight is not None:
        peer_config['weight'] = int(weight)
    else:
        peer_config.pop('weight', None)
    # The dialog shows and sends one policy as {name, direction}. The role
    # also reads {inbound, outbound}, before name/direction, and an
    # address_family key. What the dialog cannot show is not its to change:
    # a save without a policy removes only the one it showed, and a policy
    # that is set keeps the other keys of the mapping.
    _pol = peer_config.get('policy')
    _pol_map = hasattr(_pol, 'get')
    _pol_shown = _pol_map and bool(_pol.get('name') and _pol.get('direction'))
    if policy_name and policy_direction:
        if _pol_map and _pol.get(policy_direction) and (_pol.get('name'), _pol.get('direction')) != (policy_name, policy_direction):
            # name/direction would be stored but never rendered
            print(json.dumps({'success': False, 'error': f'Peer {_search_ip} already has an {policy_direction} route policy ({_pol.get(policy_direction)}) stored as policy.{policy_direction}, which this page cannot change. Edit it in the inventory, or switch Policy off to save the other settings. Nothing was changed.'}))
            sys.exit(0)
        if _pol_map:
            _pol['name'] = policy_name
            _pol['direction'] = policy_direction
        else:
            peer_config['policy'] = {
                'name': policy_name,
                'direction': policy_direction
            }
    elif _pol_shown and (_pol.get('inbound') or _pol.get('outbound')):
        # switched off in the dialog: the direction it did not show stays
        del _pol['name']
        del _pol['direction']
    elif _pol_shown or not _pol_map:
        peer_config.pop('policy', None)
    # Written only when the request asks for the other state: a hand-written
    # yes (or a false) is the same setting for the role and stays as it is
    if bool(soft_reconfiguration) != _nfa_yaml11_truth(peer_config.get('soft_reconfiguration')):
        if soft_reconfiguration:
            peer_config['soft_reconfiguration'] = True
        else:
            peer_config.pop('soft_reconfiguration', None)
    peers[remote_peer] = peer_config if peer_config else {}

    # Two-phase commit: stage host_vars (when a subinterface or a host-level
    # peer was rewritten) and bgp_profiles together, rename only after all
    # dumps succeeded
    _writes = []
    if is_subif or _host_level:
        _writes.append((host_data, host_file))
    if _bgp_dirty:
        _writes.append((bgp_data, bgp_profiles_file))
    _atomic_write_many(yaml, _writes)

    print(json.dumps({
        'success': True,
        'message': f'Updated external peer {remote_peer} on {device}' + (f' ({interface})' if interface else ''),
        'bgp_profile': bgp_profile,
        'bfd_updated': True
    }))

except Exception as e:
    import traceback
    print(json.dumps({'success': False, 'error': str(e), 'trace': traceback.format_exc()}))
PYTHON
        ;;
    list-vtep-devices)
        # List all VTEP devices (devices with vtep.state: true)
        python3 << 'PYTHON'
import json
import yaml  # PyYAML - faster for read-only operations
import os
import sys
import glob

class _HostLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    pass
# A value that ansible-vault encrypted (!vault) is no reason to leave out the device
_HostLoader.add_multi_constructor('!', lambda _loader, _tag, _node: _node.value if isinstance(_node, yaml.ScalarNode) else None)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))

try:
    host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')
    # Fallback: try inventory.ini first, then hosts
    hosts_file = None
    for name in ['inventory.ini', 'hosts']:
        path = os.path.join(ansible_dir, 'inventory', name)
        if os.path.exists(path):
            hosts_file = path
            break

    # Build hostname -> IP mapping from hosts file
    host_ips = {}
    if hosts_file:
        with open(hosts_file, 'r', errors='replace') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and not line.startswith('[') and '=' in line:
                    parts = line.split()
                    hostname = parts[0]
                    for part in parts[1:]:
                        if part.startswith('ansible_host='):
                            host_ips[hostname] = part.split('=')[1]
                            break
    
    # Find all devices with vtep.state: true
    # (host_vars may use either extension; .yaml wins when both exist)
    vtep_devices = []
    load_errors = {}
    seen_hosts = set()

    for host_file in glob.glob(os.path.join(host_vars_dir, '*.yaml')) + glob.glob(os.path.join(host_vars_dir, '*.yml')):
        hostname = os.path.basename(host_file).rsplit('.', 1)[0]
        if hostname in seen_hosts:
            continue
        seen_hosts.add(hostname)

        try:
            with open(host_file, 'r') as f:
                host_data = yaml.load(f, Loader=_HostLoader) or {}
            
            # Check if vtep.state is true
            vtep_config = host_data.get('vtep') or {}
            if vtep_config.get('state', False):
                vtep_devices.append({
                    'hostname': hostname,
                    'ip': host_ips.get(hostname, '')
                })
        except (yaml.YAMLError, OSError, AttributeError) as e:
            # Surface per-file failures so partial results are visibly partial
            sys.stderr.write(f'list-vtep-devices: {os.path.basename(host_file)}: {e}\n')
            load_errors[os.path.basename(host_file)] = str(e)

    # Sort by hostname
    vtep_devices.sort(key=lambda x: x['hostname'])

    _resp = {
        'success': True,
        'devices': vtep_devices,
        'count': len(vtep_devices)
    }
    if load_errors:
        _resp['errors'] = load_errors
        _resp['warning'] = 'Some host_vars files could not be parsed: ' + ', '.join(load_errors)
    print(json.dumps(_resp))

except Exception as e:
    import traceback
    print(json.dumps({'success': False, 'error': str(e), 'trace': traceback.format_exc()}))
PYTHON
        ;;
    list-external-peers)
        # List all external BGP peers across all devices
        python3 << 'PYTHON'
import json
import yaml  # PyYAML - faster for read-only operations
import os
import re
import sys
import glob
import ipaddress

class _HostLoader(getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
    pass
# A value that ansible-vault encrypted (!vault) is no reason to leave out the device
_HostLoader.add_multi_constructor('!', lambda _loader, _tag, _node: _node.value if isinstance(_node, yaml.ScalarNode) else None)

ansible_dir = os.environ.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))

try:
    # Load BGP profiles
    bgp_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'bgp_profiles.yaml')
    bgp_profiles = {}
    profiles_with_external = {}
    # Fabric-exit peer groups of every profile, with or without peers of their
    # own: host-level peers (vrfs.<vrf>.bgp.peers) are members of them too
    exit_groups = {}
    
    if os.path.exists(bgp_profiles_file):
        with open(bgp_profiles_file, 'r') as f:
            bgp_data = yaml.load(f, Loader=_HostLoader) or {}
            bgp_profiles = bgp_data.get('bgp_profiles') or {}
    
    def _pg_bfd_on(pg_config):
        # BFD as the role renders it: bfd.profile, when set, comes before
        # enable_bfd (the rule update-bgp-profile and the VRF Report follow)
        bfd = pg_config.get('bfd')
        if isinstance(bfd, dict) and bfd.get('profile') is not None:
            return True
        return bool(pg_config.get('enable_bfd', False))

    # Find profiles with fabric_exit peer groups (fabric_exit: true tag or name == 'External')
    for profile_name, profile_config in bgp_profiles.items():
        peer_groups = (profile_config or {}).get('peer_groups') or {}
        for pg_name, pg_config in peer_groups.items():
            pg_config = pg_config or {}
            if not (pg_config.get('fabric_exit', False) or pg_name == 'External'):
                continue
            exit_groups.setdefault(profile_name, {})[pg_name] = {
                'pg_name': pg_name,
                'bfd_enabled': _pg_bfd_on(pg_config),
                'update_source': pg_config.get('update_source', '')
            }
            
            peers_data = pg_config.get('peers') or {}
            
            # Build peers dict with weight, policy, and soft_reconfiguration info
            peers_with_info = {}
            if isinstance(peers_data, dict):
                for peer_ip, peer_config in peers_data.items():
                    weight = None
                    policy_name = None
                    policy_direction = None
                    soft_reconfiguration = False
                    if isinstance(peer_config, dict):
                        weight = peer_config.get('weight')
                        # As the role reads it: an empty list or mapping is
                        # false there and true for the page
                        soft_reconfiguration = bool(peer_config.get('soft_reconfiguration', False))
                        policy = peer_config.get('policy', {})
                        if isinstance(policy, dict):
                            policy_name = policy.get('name')
                            policy_direction = policy.get('direction')
                    peers_with_info[peer_ip] = {
                        'weight': weight,
                        'policy_name': policy_name,
                        'policy_direction': policy_direction,
                        'soft_reconfiguration': soft_reconfiguration
                    }
            else:
                for peer_ip in peers_data:
                    peers_with_info[peer_ip] = {'weight': None, 'policy_name': None, 'policy_direction': None, 'soft_reconfiguration': False}
            
            if peers_with_info:
                if profile_name not in profiles_with_external:
                    profiles_with_external[profile_name] = []
                profiles_with_external[profile_name].append({
                    'pg_name': pg_name,
                    'peers': peers_with_info,
                    'bfd_enabled': _pg_bfd_on(pg_config),
                    'description': pg_config.get('description', ''),
                    'update_source': pg_config.get('update_source', '')
                })
    
    def _svi_side(host_data):
        # The side of a pair, as the role takes it: vrr_ip, else the priority
        # of MLAG, else the DF preference of EVPN multihoming
        if host_data.get('vrr_ip') is not None:
            return host_data['vrr_ip']
        for key, name, sides in (('mlag', 'priority', {1000: 'even', 2000: 'odd'}),
                                 ('evpn_mh', 'df_preference', {40000: 'even', 10000: 'odd'})):
            pair = host_data.get(key)
            if isinstance(pair, dict) and pair.get(name) is not None:
                return sides.get(pair[name])
        return None

    def _svi_of_peer(host_data, vrf_name, peer_addr):
        # The device's own end of the link to a peer that is reached through a
        # VLAN: (vlanN, address), the address empty when its side is not known
        side = _svi_side(host_data)
        paired = 'mlag' in host_data or 'evpn_mh' in host_data
        own = host_data.get('vlan_unique')
        templates = host_data.get('vlan_templates')
        if isinstance(templates, str):
            # A Jinja expression: the profiles it names can be in the list
            templates = re.findall(r"['\"]([^'\"]+)['\"]", templates)
        groups = list(own.values()) if isinstance(own, dict) else []
        groups += [vlan_profiles.get(name) for name in templates
                   if isinstance(name, (str, int))] if isinstance(templates, list) else []
        for group in groups:
            vlans = group.get('vlans') if isinstance(group, dict) else None
            for vlan_id, vlan in (vlans.items() if isinstance(vlans, dict) else ()):
                if not isinstance(vlan, dict) or (vlan.get('vrf') or 'default') != vrf_name:
                    continue
                for single, even, odd, virtual in (('ip', 'even_ip', 'odd_ip', 'vrr_vip'),
                                                   ('ip6', 'even_ip6', 'odd_ip6', 'vrr_vip6')):
                    for key in (single, even, odd, virtual):
                        try:
                            near = peer_addr in ipaddress.ip_interface(str(vlan.get(key))).network
                        except ValueError:
                            near = False
                        if near:
                            break
                    else:
                        continue
                    if vlan.get(even) and vlan.get(odd) and side in ('even', 'odd'):
                        address = vlan[even if side == 'even' else odd]
                    else:
                        address = '' if paired else vlan.get(single)
                    return f'vlan{vlan_id}', str(address or '')
        return '', ''

    def _peer_row(hostname, vrf_name, profile_name, host_data, interfaces, ext_pg, peer_ip, peer_info, source):
        # One table row. interface/local IP are the device's own end of the
        # link to the peer; source says where the peer is defined (the shared
        # profile, or the device's vrfs.<vrf>.bgp.peers).
        local_ip = ''
        interface_name = ''

        # Non-IP peer keys (e.g. BGP unnumbered interface names) skip subnet matching
        try:
            peer_addr = ipaddress.ip_address(str(peer_ip))
        except ValueError:
            peer_addr = None

        # 1) Check subinterfaces (swpX.VLAN)
        if peer_addr:
            for if_name, if_config in interfaces.items():
                if not isinstance(if_config, dict):
                    continue
                subinterfaces = if_config.get('subinterfaces') or {}
                if not isinstance(subinterfaces, dict):
                    continue
                for sub_id, sub_config in subinterfaces.items():
                    if not isinstance(sub_config, dict):
                        continue
                    sub_ip = sub_config.get('ip', '')
                    sub_vrf = sub_config.get('vrf', '')

                    if sub_vrf == vrf_name and sub_ip and '/' in sub_ip:
                        if peer_addr in ipaddress.ip_network(sub_ip, strict=False):
                            local_ip = sub_ip
                            interface_name = f"{if_name}.{sub_id}"
                            break
                if local_ip:
                    break

        # 2) Check direct interface IPs (subnet match)
        if not local_ip and peer_addr:
            for if_name, if_config in interfaces.items():
                if not isinstance(if_config, dict):
                    continue
                if_ip = if_config.get('ip', '')
                if not if_ip or '/' not in if_ip:
                    continue
                if_vrf = if_config.get('vrf', 'default')
                if if_vrf != vrf_name:
                    continue
                if peer_addr in ipaddress.ip_network(if_ip, strict=False):
                    local_ip = if_ip
                    interface_name = if_name
                    break

        # 3) The SVI of a VLAN, from vlan_unique or the vlan_templates
        if not local_ip and peer_addr:
            interface_name, local_ip = _svi_of_peer(host_data, vrf_name, peer_addr)

        # 4) Fallback to update_source (eBGP multihop / loopback)
        if not interface_name and ext_pg.get('update_source', ''):
            local_ip = ext_pg['update_source']
            interface_name = 'lo'

        return {
            'device': hostname,
            'vrf': str(vrf_name),  # a VRF named 100 is a number in YAML
            'bgp_profile': profile_name,
            'peer_group': ext_pg['pg_name'],
            'source': source,
            'shared_with': [],
            'interface': interface_name,
            'local_ip': local_ip.split('/')[0] if local_ip else '',
            'local_ip_cidr': local_ip if local_ip else '',
            'remote_peer': str(peer_ip),
            'weight': peer_info.get('weight'),
            'policy_name': peer_info.get('policy_name'),
            'policy_direction': peer_info.get('policy_direction'),
            'soft_reconfiguration': bool(peer_info.get('soft_reconfiguration', False)),
            'bfd_enabled': ext_pg['bfd_enabled']
        }

    # Load all devices and find those using external profiles
    # (host_vars may use either extension; .yaml wins when both exist)
    peers = []
    devices = []
    load_errors = {}
    seen_hosts = set()
    host_vars_dir = os.path.join(ansible_dir, 'inventory', 'host_vars')

    vlan_profiles = {}
    vlan_profiles_file = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all', 'vlan_profiles.yaml')
    if os.path.exists(vlan_profiles_file):
        try:
            with open(vlan_profiles_file, 'r') as f:
                vlan_data = yaml.load(f, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader))
            vlan_profiles = vlan_data['vlan_profiles'] if isinstance(vlan_data['vlan_profiles'], dict) else {}
        except (KeyError, TypeError):
            pass
        except (yaml.YAMLError, OSError, ValueError) as e:   # ValueError: not UTF-8
            load_errors['vlan_profiles.yaml'] = str(e)

    for host_file in glob.glob(os.path.join(host_vars_dir, '*.yaml')) + glob.glob(os.path.join(host_vars_dir, '*.yml')):
        hostname = os.path.basename(host_file).rsplit('.', 1)[0]
        if hostname in seen_hosts:
            continue
        seen_hosts.add(hostname)

        # Per-file guard (same degradation as list-vtep-devices): one broken
        # host_vars file must not blank the whole Fabric Exit page
        try:
            with open(host_file, 'r') as f:
                host_data = yaml.load(f, Loader=_HostLoader) or {}
            if not isinstance(host_data, dict):
                host_data = {}

            # Check VRFs for external BGP profiles (hand-edited files may
            # carry null-valued stanzas, hence the isinstance guards)
            vrfs = host_data.get('vrfs') or {}
            interfaces = host_data.get('interfaces') or {}
            if not isinstance(vrfs, dict):
                vrfs = {}
            if not isinstance(interfaces, dict):
                interfaces = {}
            has_external = False

            for vrf_name, vrf_config in vrfs.items():
                if not isinstance(vrf_config, dict):
                    continue
                bgp_config = vrf_config.get('bgp') or {}
                profile_name = bgp_config.get('bgp_profile', '') if isinstance(bgp_config, dict) else ''

                if profile_name in profiles_with_external:
                    has_external = True

                    for ext_pg in profiles_with_external[profile_name]:
                        peers_data = ext_pg['peers']

                        for peer_ip, peer_info in peers_data.items():
                            peers.append(_peer_row(hostname, vrf_name, profile_name, host_data, interfaces, ext_pg, peer_ip, peer_info, 'profile'))

                # Host-level peers (vrfs.<vrf>.bgp.peers) that are members of
                # a fabric-exit peer group of the VRF's profile. A peer without
                # its own peer_group is in the group the role puts it in: the
                # first peer group of the profile that is not a
                # dynamic-neighbor listen-range group.
                host_peers = bgp_config.get('peers') if isinstance(bgp_config, dict) else None
                profile_exit = exit_groups.get(profile_name) or {}
                if isinstance(host_peers, (dict, list)) and profile_exit:
                    dyn = bgp_config.get('dynamic_neighbor')
                    ranges = dyn.get('listen_range') if isinstance(dyn, dict) else None
                    dyn_pgs = set(str(v) for v in ranges.values()) if isinstance(ranges, dict) else set()
                    default_pg = next((n for n in bgp_profiles[profile_name].get('peer_groups', {}) if str(n) not in dyn_pgs), None)
                    for peer_ip in host_peers:
                        peer_config = host_peers[peer_ip] if isinstance(host_peers, dict) else None
                        if not isinstance(peer_config, dict):
                            peer_config = {}
                        pg_name = peer_config.get('peer_group') or default_pg
                        if pg_name not in profile_exit:
                            continue
                        policy = peer_config.get('policy')
                        if not isinstance(policy, dict):
                            policy = {}
                        has_external = True
                        peers.append(_peer_row(hostname, vrf_name, profile_name, host_data, interfaces, profile_exit[pg_name], peer_ip, {
                            'weight': peer_config.get('weight'),
                            'policy_name': policy.get('name'),
                            'policy_direction': policy.get('direction'),
                            'soft_reconfiguration': bool(peer_config.get('soft_reconfiguration', False))
                        }, 'host'))

            if has_external:
                devices.append({'hostname': hostname})
        except (yaml.YAMLError, OSError, AttributeError, TypeError, ValueError) as e:
            # Surface per-file failures so partial results are visibly partial
            sys.stderr.write(f'list-external-peers: {os.path.basename(host_file)}: {e}\n')
            load_errors[os.path.basename(host_file)] = str(e)

    # Sort peers by device, then vrf
    peers.sort(key=lambda x: (x['device'], x['vrf'], x['remote_peer']))

    # A profile-level peer is one entry of the shared bgp_profiles.yaml: each
    # of its rows names the other device/VRF rows that are the same entry.
    # Only rows of this list are named: the write actions also count
    # group_vars files and name every user when they ask for confirmation.
    same_entry = {}
    for row in peers:
        if row['source'] == 'profile':
            same_entry.setdefault((row['bgp_profile'], row['peer_group'], row['remote_peer']), []).append(row)
    for rows in same_entry.values():
        for row in rows:
            row['shared_with'] = [f"{other['device']}/{other['vrf']}" for other in rows if other is not row]

    _resp = {
        'success': True,
        'peers': peers,
        'devices': devices,
        'bgp_profiles': {k: {'has_external': True, 'peer_group': next(iter(v)), 'bfd_enabled': any(pg['bfd_enabled'] for pg in v.values())} for k, v in exit_groups.items()}
    }
    if load_errors:
        _resp['errors'] = load_errors
        _resp['warning'] = 'Some {} files could not be parsed: '.format(
            'inventory' if 'vlan_profiles.yaml' in load_errors else 'host_vars') + ', '.join(load_errors)
    print(json.dumps(_resp))

except Exception as e:
    import traceback
    print(json.dumps({'success': False, 'error': str(e), 'trace': traceback.format_exc()}))
PYTHON
        ;;
    get-device-reports)
        # What the reports of the last scan say about one switch, for the Findings of the Details page
        if [[ -x /usr/local/bin/nfa-config ]]; then
            eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
        fi
        _device=$(python3 -c 'import os, urllib.parse as u; print(u.parse_qs(os.environ.get("QUERY_STRING", "")[:4096]).get("device", [""])[0])')
        _name='^[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}$'
        if [[ ! "$_device" =~ $_name ]]; then
            echo '{"success": false, "error": "Invalid device name format"}'
        else
            python3 "$NFA_DIR/device_reports.py" "${WEB_ROOT:-/var/www/html}" "$NFA_DIR" "$_device" ||
                echo '{"success": false, "error": "The reports could not be read"}'
        fi
        ;;
    get-device-data)
        # Get all monitoring data for a specific device
        # Parse the query inside the quoted Python block.  Interpolating a
        # decoded device name into Python source made malformed query values a
        # code-injection and parser-confusion boundary.
        if [[ -x /usr/local/bin/nfa-config ]]; then
            eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
        fi
        # Freshness window honors /etc/nfa.conf; export only when set so
        # the heredoc's own default stays authoritative otherwise.
        if [[ -n "${MONITOR_DATA_MAX_AGE_MINUTES:-}" ]]; then
            export MONITOR_DATA_MAX_AGE_MINUTES
        fi
        python3 << 'PYTHON'
import json
import math
import os
import re
import time
import urllib.parse
from datetime import datetime, timezone


def fail(message):
    print(json.dumps({'success': False, 'error': message}))
    raise SystemExit(0)


raw_query = os.environ.get('QUERY_STRING', '')
if len(raw_query) > 4096:
    fail('Query string is too large')
try:
    query = urllib.parse.parse_qs(
        raw_query,
        keep_blank_values=True,
        encoding='utf-8',
        errors='strict',
        max_num_fields=32,
    )
except (UnicodeError, ValueError):
    fail('Invalid query string')

device_values = query.get('device', [])
if not device_values or not device_values[0].strip():
    fail('Missing device parameter')
if len(device_values) != 1:
    fail('Device parameter must be specified once')
device = device_values[0].strip()
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    fail('Invalid device name format')

monitor_dir = os.path.join(
    os.environ.get('WEB_ROOT', '/var/www/html'), 'monitor-results'
)
try:
    max_age_minutes = float(
        os.environ.get('MONITOR_DATA_MAX_AGE_MINUTES', '30')
    )
    if not math.isfinite(max_age_minutes):
        raise ValueError('freshness window must be finite')
    max_age_seconds = max(max_age_minutes, 0.0) * 60.0
except ValueError:
    max_age_seconds = 1800.0
now = time.time()


def timestamp_epoch(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        candidate = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            candidate = float(text)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
                # Legacy BGP files used datetime.now().isoformat(), which is
                # naive local time. datetime.timestamp() preserves that
                # producer contract; replacing tzinfo with UTC would move
                # fresh data into the future on non-UTC servers. Aware values
                # retain their explicit offset through the same operation.
                candidate = parsed.timestamp()
            except ValueError:
                return None
    else:
        return None
    return candidate if math.isfinite(candidate) and candidate >= 0 else None


def iso_timestamp(epoch):
    if epoch is None:
        return None
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace(
            '+00:00', 'Z'
        )
    except (OSError, OverflowError, ValueError):
        return None


def unavailable_source(path, reason, file_epoch=None):
    return {
        'status': 'unavailable',
        'available': False,
        'current': False,
        'stale': False,
        'timestamp': None,
        'file_timestamp': iso_timestamp(file_epoch),
        'age_seconds': None,
        'max_age_seconds': int(max_age_seconds),
        'record_count': None,
        'reason': reason,
    }


def source_metadata(path, embedded_timestamp=None):
    try:
        file_epoch = os.path.getmtime(path)
    except OSError:
        return unavailable_source(path, 'Source file is missing')
    embedded_epoch = timestamp_epoch(embedded_timestamp)
    if embedded_timestamp is not None and embedded_epoch is None:
        return unavailable_source(
            path, 'Source timestamp is invalid', file_epoch=file_epoch
        )
    source_epoch = embedded_epoch if embedded_epoch is not None else file_epoch
    if source_epoch > now + 300:
        return unavailable_source(
            path, 'Source timestamp is in the future', file_epoch=file_epoch
        )
    age_seconds = max(0.0, now - source_epoch)
    stale = age_seconds > max_age_seconds
    return {
        'status': 'stale' if stale else 'current',
        'available': True,
        'current': not stale,
        'stale': stale,
        'timestamp': iso_timestamp(source_epoch),
        'file_timestamp': iso_timestamp(file_epoch),
        'age_seconds': int(age_seconds),
        'max_age_seconds': int(max_age_seconds),
        'record_count': 0,
        'reason': (
            'Source is older than the configured freshness window'
            if stale else None
        ),
    }


def load_json_source(filename):
    path = os.path.join(monitor_dir, filename)
    try:
        file_epoch = os.path.getmtime(path)
    except OSError:
        return None, unavailable_source(path, 'Source file is missing')
    try:
        with open(path, 'r', encoding='utf-8') as source:
            payload = json.load(source)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None, unavailable_source(
            path, 'Source file is unreadable or invalid', file_epoch=file_epoch
        )
    if not isinstance(payload, dict):
        return None, unavailable_source(
            path, 'Source payload must be a JSON object', file_epoch=file_epoch
        )
    return payload, None


def mark_unavailable(metadata, reason):
    metadata.update({
        'status': 'unavailable',
        'available': False,
        'current': False,
        'stale': False,
        'age_seconds': metadata.get('age_seconds'),
        'record_count': None,
        'reason': reason,
    })


def valid_count(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def read_pipeline_marker():
    path = os.path.join(monitor_dir, '.nfa-stale')
    try:
        file_epoch = os.path.getmtime(path)
        with open(path, 'r', encoding='utf-8', errors='replace') as marker_file:
            content = marker_file.read(16384)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return {
            'status': 'stale',
            'timestamp': iso_timestamp(timestamp_epoch(file_epoch) if 'file_epoch' in locals() else None),
            'reason': f'Could not read pipeline stale marker: {exc}',
        }
    values = {}
    for line in content.splitlines():
        key, separator, value = line.partition('=')
        if separator and key in {'status', 'timestamp', 'reason'}:
            values[key] = value.strip()
    marker_status = values.get('status') or 'stale'
    marker_epoch = timestamp_epoch(values.get('timestamp'))
    return {
        'status': marker_status,
        'timestamp': iso_timestamp(marker_epoch if marker_epoch is not None else file_epoch),
        'reason': values.get('reason') or 'Pipeline publication is not current',
    }


def read_current_manifest():
    path = os.path.join(monitor_dir, '.nfa-current.json')
    try:
        with open(path, 'r', encoding='utf-8') as manifest_file:
            manifest = json.load(manifest_file)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(manifest, dict)
        or manifest.get('status') != 'current'
        or manifest.get('pipeline_complete') is not True
        or not isinstance(manifest.get('analyses'), list)
        or not all(isinstance(item, str) for item in manifest.get('analyses', []))
        or not isinstance(manifest.get('skipped', []), list)
        or not all(isinstance(item, str) for item in manifest.get('skipped', []))
    ):
        return None
    completed_epoch = timestamp_epoch(manifest.get('completed_at'))
    if (
        completed_epoch is None
        or completed_epoch > now + 300
        or now - completed_epoch > max_age_seconds
    ):
        return None
    return manifest


def apply_pipeline_marker(metadata, marker):
    if not marker:
        return
    marker_reason = (
        f"Pipeline {marker.get('status', 'stale')}: "
        f"{marker.get('reason', 'publication is not current')}"
    )
    prior_reason = metadata.get('reason')
    metadata['reason'] = (
        f'{prior_reason}; {marker_reason}' if prior_reason else marker_reason
    )
    metadata['pipeline_status'] = marker.get('status')
    metadata['pipeline_timestamp'] = marker.get('timestamp')
    if metadata.get('status') != 'unavailable':
        metadata.update({
            'status': 'stale',
            'current': False,
            'stale': True,
        })


pipeline_marker = read_pipeline_marker()
current_manifest = read_current_manifest()

result = {
    'success': True,
    'device': device,
    # Null means that the source is unavailable.  An empty list/object is only
    # emitted for a valid current snapshot, avoiding false healthy zeroes.
    'optical': None,
    'logs': None,
    'bgp': None,
    'sources': {},
    'timestamps': {},
    'last_update': None,
    'pipeline': (
        {'status': 'stale', **pipeline_marker}
        if pipeline_marker else (
            {
                'status': 'current',
                'timestamp': current_manifest.get('completed_at'),
                'reason': None,
            }
            if current_manifest else None
        )
    ),
}

try:
    # Optical: current_optical_stats is the collection snapshot.  Historical
    # readings must never be presented as current device state.  The
    # snapshot lives in per-device optical-history/ shards; the monolithic
    # optical_history.json remains the fallback until its one-time
    # migration runs.
    optical_shard_dir = os.path.join(monitor_dir, 'optical-history')
    if os.path.isdir(optical_shard_dir):
        shard_relative = os.path.join('optical-history', device + '.json')
        optical_source_path = os.path.join(monitor_dir, shard_relative)
        if os.path.exists(optical_source_path):
            shard_payload, optical_error = load_json_source(shard_relative)
            optical_data = None if optical_error else {
                'current_optical_stats': shard_payload.get('current'),
                'last_update': shard_payload.get('updated_at'),
            }
        else:
            # A device with no optical ports on record has no shard file;
            # the analyzer refreshes the directory timestamp every run, so
            # freshness still tracks the pipeline.
            optical_source_path = optical_shard_dir
            optical_data = {'current_optical_stats': {}, 'last_update': None}
            optical_error = None
    else:
        optical_source_path = os.path.join(monitor_dir, 'optical_history.json')
        optical_data, optical_error = load_json_source('optical_history.json')
    if optical_error:
        optical_meta = optical_error
    else:
        optical_meta = source_metadata(
            optical_source_path,
            optical_data.get('last_update'),
        )
        current_stats = optical_data.get('current_optical_stats')
        manifest_analyses = set(current_manifest.get('analyses', [])) if current_manifest else set()
        manifest_skipped = set(current_manifest.get('skipped', [])) if current_manifest else set()
        if current_manifest and 'optical' in manifest_skipped:
            mark_unavailable(optical_meta, 'Optical analysis was skipped in the current pipeline')
        elif not isinstance(current_stats, dict):
            mark_unavailable(optical_meta, 'Current optical snapshot is unavailable')
        elif not current_stats:
            if (
                current_manifest
                and not pipeline_marker
                and 'optical' in manifest_analyses
                and 'optical' not in manifest_skipped
            ):
                # A completed manifest proves the analyzer intentionally
                # published an empty snapshot (for example, an all-DAC fabric).
                result['optical'] = []
                optical_meta['record_count'] = 0
                optical_meta['device_records_present'] = False
                optical_meta['empty_snapshot_validated'] = True
            else:
                mark_unavailable(optical_meta, 'Current optical snapshot is empty and unverified')
        else:
            device_optical = []
            prefix = device + ':'
            for port_key, stats in current_stats.items():
                if not isinstance(port_key, str) or not port_key.startswith(prefix):
                    continue
                if not isinstance(stats, dict):
                    continue
                port_name = port_key.split(':', 1)[1]
                if not port_name:
                    continue
                device_optical.append({
                    'port': port_name,
                    'health': stats.get('health_status', 'unknown'),
                    'rx_power_dbm': stats.get('rx_power_dbm'),
                    'tx_power_dbm': stats.get('tx_power_dbm'),
                    'temperature_c': stats.get('temperature_c'),
                    'link_margin_db': stats.get('link_margin_db'),
                    'timestamp': iso_timestamp(
                        timestamp_epoch(stats.get('last_updated'))
                    ),
                })
            result['optical'] = sorted(
                device_optical, key=lambda entry: entry['port']
            )
            optical_meta['record_count'] = len(device_optical)
            optical_meta['device_records_present'] = bool(device_optical)
    result['sources']['optical'] = optical_meta

    # Logs: require an explicit device record.  Missing/partial coverage is not
    # equivalent to a healthy device with zero events.
    log_data, log_error = load_json_source('log_summary.json')
    collection_status = ''
    if log_error:
        log_meta = log_error
    else:
        log_meta = source_metadata(
            os.path.join(monitor_dir, 'log_summary.json'),
            log_data.get('timestamp'),
        )
        coverage = log_data.get('coverage')
        collection_status = str(log_data.get('collection_status', '')).lower()
        partial_devices = set()
        current_devices = None
        if isinstance(coverage, dict):
            if isinstance(coverage.get('partial_devices'), list):
                partial_devices = {
                    name for name in coverage['partial_devices']
                    if isinstance(name, str)
                }
            if isinstance(coverage.get('current_devices'), list):
                current_devices = {
                    name for name in coverage['current_devices']
                    if isinstance(name, str)
                }
        counts_by_device = log_data.get('device_counts')
        counts = (
            counts_by_device.get(device)
            if isinstance(counts_by_device, dict) else None
        )
        if collection_status == 'unavailable':
            mark_unavailable(log_meta, 'Log collection is unavailable')
        elif device in partial_devices or (
            current_devices is not None and device not in current_devices
        ):
            mark_unavailable(log_meta, 'No complete current log collection for device')
        elif not isinstance(counts, dict):
            mark_unavailable(log_meta, 'No current log summary for device')
        elif not all(valid_count(counts.get(level)) for level in (
            'critical', 'warning', 'error', 'info'
        )):
            mark_unavailable(log_meta, 'Current log summary is malformed')
        else:
            result['logs'] = {
                level: int(counts[level])
                for level in ('critical', 'warning', 'error', 'info')
            }
            log_meta['record_count'] = sum(result['logs'].values())
    result['sources']['logs'] = log_meta
    if (
        result['sources'].get('optical', {}).get('empty_snapshot_validated')
        and collection_status == 'unavailable'
    ):
        # A completed optical analyzer with zero rows is only a trustworthy
        # all-DAC/no-optics result when the same pipeline had device telemetry.
        result['optical'] = None
        mark_unavailable(
            result['sources']['optical'],
            'Optical collection has no device telemetry in the current pipeline',
        )
    elif (
        result['sources'].get('optical', {}).get('device_records_present') is False
        and log_meta.get('status') != 'current'
    ):
        # A non-empty fabric-wide optical snapshot does not prove that this
        # particular device was collected. Only current per-device coverage
        # may turn zero matching rows into a trustworthy all-DAC/no-optics []
        # result.
        result['optical'] = None
        mark_unavailable(
            result['sources']['optical'],
            'No complete current device collection validates empty optical data',
        )

    # BGP has the same current-vs-history distinction.  Preserve the compact
    # response rows expected by existing clients while sourcing current stats.
    bgp_data, bgp_error = load_json_source('bgp_history.json')
    if bgp_error:
        bgp_meta = bgp_error
    else:
        current_bgp = bgp_data.get('current_bgp_stats')
        device_bgp = (
            current_bgp.get(device) if isinstance(current_bgp, dict) else None
        )
        data_status = (
            str(device_bgp.get('data_status', '')).strip().lower()
            if isinstance(device_bgp, dict) else ''
        )
        selected_bgp = device_bgp
        if data_status == 'stale' and isinstance(
            device_bgp.get('last_known_stats'), dict
        ):
            selected_bgp = device_bgp['last_known_stats']
        bgp_timestamp = (
            selected_bgp.get('last_update')
            if isinstance(selected_bgp, dict) else bgp_data.get('last_update')
        )
        bgp_meta = source_metadata(
            os.path.join(monitor_dir, 'bgp_history.json'), bgp_timestamp
        )
        coverage = bgp_data.get('collection_coverage')
        unavailable_devices = set()
        if isinstance(coverage, dict) and isinstance(
            coverage.get('unavailable_bgp_devices'), list
        ):
            unavailable_devices = {
                name for name in coverage['unavailable_bgp_devices']
                if isinstance(name, str)
            }
        if not isinstance(current_bgp, dict):
            mark_unavailable(bgp_meta, 'Current BGP snapshot is unavailable')
        elif not isinstance(device_bgp, dict):
            mark_unavailable(bgp_meta, 'No current BGP summary for device')
        elif data_status == 'unknown':
            mark_unavailable(
                bgp_meta,
                'BGP collection is unavailable for device: '
                + str(device_bgp.get('collection_error') or 'unknown collection state'),
            )
        elif data_status not in {'', 'current', 'stale'}:
            mark_unavailable(bgp_meta, 'Current BGP summary has an invalid data status')
        elif data_status in {'', 'current'} and device in unavailable_devices:
            mark_unavailable(bgp_meta, 'BGP collection coverage is unavailable for device')
        elif not isinstance(selected_bgp, dict) or not isinstance(
            selected_bgp.get('neighbors'), list
        ):
            mark_unavailable(bgp_meta, 'Current BGP summary is malformed')
        else:
            rows = []
            for neighbor in selected_bgp['neighbors']:
                if not isinstance(neighbor, dict):
                    continue
                rows.append({
                    'neighbor': (
                        neighbor.get('neighbor')
                        or neighbor.get('neighbor_ip')
                        or neighbor.get('neighbor_name')
                    ),
                    'state': neighbor.get('state', 'unknown'),
                    'vrf': neighbor.get('vrf', 'default'),
                    'uptime': neighbor.get('uptime'),
                    'prefixes_received': neighbor.get('prefixes_received'),
                })
            result['bgp'] = rows
            bgp_meta['record_count'] = len(rows)
            bgp_meta['data_status'] = data_status or 'legacy-current'
            if data_status == 'stale':
                collection_error = str(
                    device_bgp.get('collection_error') or 'collection is stale'
                )
                prior_reason = bgp_meta.get('reason')
                bgp_meta.update({
                    'status': 'stale',
                    'available': True,
                    'current': False,
                    'stale': True,
                    'reason': (
                        f'{prior_reason}; {collection_error}'
                        if prior_reason else collection_error
                    ),
                })
    result['sources']['bgp'] = bgp_meta

    for metadata in result['sources'].values():
        apply_pipeline_marker(metadata, pipeline_marker)

    # Keep the wire contract unambiguous for every client, not just the
    # Device Details UI: unavailable sources never carry apparently usable
    # measurements or counts. Stale sources remain visible and labeled stale.
    for source_name, payload_name in (
        ('optical', 'optical'), ('logs', 'logs'), ('bgp', 'bgp')
    ):
        if result['sources'][source_name].get('status') == 'unavailable':
            result[payload_name] = None
            result['sources'][source_name]['record_count'] = None

    source_epochs = []
    for source_name, metadata in result['sources'].items():
        result['timestamps'][source_name] = metadata.get('timestamp')
        epoch = timestamp_epoch(metadata.get('timestamp'))
        if epoch is not None:
            source_epochs.append(epoch)
    if source_epochs:
        result['last_update'] = iso_timestamp(max(source_epochs))
    statuses = {metadata['status'] for metadata in result['sources'].values()}
    if pipeline_marker:
        result['collection_status'] = 'stale'
        result['collection_reason'] = (
            f"Pipeline {pipeline_marker.get('status', 'stale')}: "
            f"{pipeline_marker.get('reason', 'publication is not current')}"
        )
    elif 'stale' in statuses:
        result['collection_status'] = 'stale'
        result['collection_reason'] = 'One or more device data sources are stale'
    elif 'current' in statuses and 'unavailable' in statuses:
        result['collection_status'] = 'partial'
        result['collection_reason'] = 'One or more device data sources are unavailable'
    elif 'current' in statuses:
        result['collection_status'] = 'current'
    else:
        result['collection_status'] = 'unavailable'

    print(json.dumps(result))

except Exception as exc:
    print(json.dumps({'success': False, 'error': str(exc)}))
PYTHON
        ;;
    download-file)
        # Download a file from a device (for cl-support bundles and PCAP files)
        # Header already printed at script start
        python3 << 'PYDOWNLOAD'
import os
import re
import json
import hashlib
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import PurePosixPath


def fail(message):
    print(json.dumps({'success': False, 'error': message}))
    raise SystemExit(0)


def safe_device_component(value):
    component = re.sub(r'[^A-Za-z0-9-]', '_', value)
    if len(component) > 80:
        digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]
        component = f'{component[:64]}_{digest}'
    return component


raw_query = os.environ.get('QUERY_STRING', '')
if len(raw_query) > 4096:
    fail('Query string is too large')
try:
    query = urllib.parse.parse_qs(
        raw_query,
        keep_blank_values=True,
        encoding='utf-8',
        errors='strict',
        max_num_fields=32,
    )
except (UnicodeError, ValueError):
    fail('Invalid query string')


def single_query_value(name):
    values = query.get(name, [])
    if not values:
        fail(f'Missing {name} parameter')
    if len(values) != 1:
        fail(f'{name.capitalize()} parameter must be specified once')
    if not values[0]:
        fail(f'Missing {name} parameter')
    return values[0]


device = single_query_value('device').strip()
file_path = single_query_value('file')

if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    fail('Invalid device name format')

if (
    len(file_path) > 512
    or '..' in file_path
    or not (
        re.fullmatch(
            r'/var/support/cl_support[A-Za-z0-9_.:-]{0,180}'
            r'\.(?:txz|tar\.xz|tar\.gz)',
            file_path,
        )
        or re.fullmatch(
            r'/tmp/capture_[A-Za-z0-9_.:-]{1,220}\.pcap',
            file_path,
        )
    )
):
    fail(
        'Only cl-support files from /var/support/ or PCAP files from /tmp/ '
        'can be downloaded'
    )

filename = PurePosixPath(file_path).name
if (
    not filename
    or filename in {'.', '..'}
    or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,239}', filename) is None
):
    fail('Invalid download filename')

# Read config from nfa.conf (same method as run-device-command)
def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))
web_root = os.environ.get('WEB_ROOT', '/var/www/html')

# Get device IP and username
# Priority: devices.yaml (always available) -> Ansible inventory (optional)
device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found in inventory or devices.yaml'}))
    exit()

# Create downloads directory
download_dir = os.path.join(web_root, 'downloads')
os.makedirs(download_dir, mode=0o770, exist_ok=True)
try:
    os.chmod(download_dir, 0o770)       # of an earlier version: open to every account of the server
except OSError:
    pass

# Sweep stale local copies before staging a new one (mirrors the 60-min
# remote /tmp sweep in the capture actions): cl-support bundles are tens to
# hundreds of MB and nothing else ever prunes WEB_ROOT/downloads, so repeated
# downloads would grow the web root without bound and keep switch configs/logs
# web-served indefinitely.
try:
    _sweep_cutoff = time.time() - 60 * 60
    with os.scandir(download_dir) as _entries:
        for _entry in _entries:
            if not (_entry.name.startswith('nfa-') or _entry.name.startswith('.download-')):
                continue
            try:
                if _entry.is_file(follow_symlinks=False) and _entry.stat(follow_symlinks=False).st_mtime < _sweep_cutoff:
                    os.unlink(_entry.path)
            except OSError:
                continue
except OSError:
    pass

storage_extension = next(
    extension for extension in ('.tar.xz', '.tar.gz', '.pcap', '.txz')
    if filename.endswith(extension)
)
storage_name = (
    f'nfa-{safe_device_component(device)}-'
    f'{secrets.token_hex(12)}{storage_extension}'
)
local_file = os.path.join(download_dir, storage_name)

# Copy file using SSH + cat (uses same sudo -u nfa_user as run-device-command)
temporary_file = None
try:
    ssh_command = [
        'sudo', '-u', nfa_user,
        'ssh', '-o', 'StrictHostKeyChecking=no', '-o', 'ConnectTimeout=30', '-o', 'BatchMode=yes',
        # Neither the login banner nor "HOST IDENTIFICATION HAS CHANGED" of a
        # switch that was installed again stands in front of the reason. No
        # password is ever sent here, so ssh went on after that warning, too.
        '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
        '-o', 'ServerAliveInterval=30',
        f'{ssh_user}@{device_ip}',
        f'cat -- {shlex.quote(file_path)}'
    ]

    with tempfile.NamedTemporaryFile(
        mode='wb', dir=download_dir, prefix='.download-', delete=False
    ) as output, tempfile.TemporaryFile() as errput:
        temporary_file = output.name
        # A silent 120s ssh cat gives nginx no body bytes for longer than its
        # read timeout, which cuts the request at 60s on large cl-support
        # bundles. Emit JSON-whitespace keepalive bytes while the transfer
        # streams to the staging file; the leading newlines are ignored by
        # the client's response.json(). The 120s cap is for a line on which
        # nothing arrives: a large bundle over a slow one needs longer.
        proc = subprocess.Popen(ssh_command, stdout=output, stderr=errput)
        arrived, deadline = 0, time.monotonic() + 120
        while True:
            try:
                proc.wait(timeout=10)
                break
            except subprocess.TimeoutExpired:
                size = os.fstat(output.fileno()).st_size
                if size > arrived:
                    arrived, deadline = size, time.monotonic() + 120
                if time.monotonic() >= deadline:
                    try:
                        proc.kill()
                        proc.wait()
                    except PermissionError:
                        pass        # sudo may belong to root; ssh ends by itself
                    raise
                sys.stdout.write('\n')
                sys.stdout.flush()
        errput.seek(0)
        stderr_bytes = errput.read(65536)

    if (
        proc.returncode == 0
        and os.path.exists(temporary_file)
        and os.path.getsize(temporary_file) > 0
    ):
        os.chmod(temporary_file, 0o664)
        os.replace(temporary_file, local_file)
        temporary_file = None
        download_url = '/downloads/' + urllib.parse.quote(
            storage_name, safe='._-:'
        )
        print(json.dumps({
            'success': True,
            'download_url': download_url,
            'filename': filename,
        }))
    else:
        stderr = stderr_bytes.decode('utf-8', errors='replace').strip()
        print(json.dumps({
            'success': False,
            'error': ('SSH cat failed: ' + stderr)[:200],
            'exit_code': proc.returncode,
        }))
except subprocess.TimeoutExpired:
    print(json.dumps({'success': False, 'error': 'Download timeout'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
finally:
    if temporary_file and os.path.exists(temporary_file):
        os.unlink(temporary_file)
PYDOWNLOAD
        exit 0
        ;;
    start-clsupport)
        # Start cl-support in background
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_CLSUPPORT'
import json
import subprocess
import re
import os
import fcntl
import hashlib
import stat

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

def fail(message):
    print(json.dumps({'success': False, 'error': message}))
    raise SystemExit(0)


def lock_device_key(value):
    component = re.sub(r'[^A-Za-z0-9-]', '_', value)
    digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]
    return f'{component[:48]}_{digest}'


try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except (TypeError, ValueError, json.JSONDecodeError):
    fail('Invalid JSON body')
if not isinstance(data, dict):
    fail('JSON body must be an object')

device = data.get('device', '')
if not isinstance(device, str):
    fail('Device must be text')
device = device.strip()
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    fail('Invalid device name format')

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))

# Get device IP and username from devices.yaml -> Ansible inventory fallback
device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found in devices.yaml or inventory'}))
    exit()

try:
    lock_path = (
        f'/tmp/nfa-start-clsupport-{lock_device_key(device)}.lock'
    )
    if not hasattr(os, 'O_NOFOLLOW'):
        raise RuntimeError('Secure lock files are not supported on this host')
    lock_flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    if hasattr(os, 'O_CLOEXEC'):
        lock_flags |= os.O_CLOEXEC
    lock_fd = os.open(lock_path, lock_flags, 0o600)
    lock_metadata = os.fstat(lock_fd)
    if (
        not stat.S_ISREG(lock_metadata.st_mode)
        or lock_metadata.st_uid != os.geteuid()
    ):
        os.close(lock_fd)
        raise PermissionError('Unsafe cl-support lock file')
    os.fchmod(lock_fd, 0o600)
    with os.fdopen(lock_fd, 'w') as lock_file:
        # Serialize the remote check and launch so two browser sessions cannot
        # both observe "not running" and start expensive bundles concurrently.
        fcntl.flock(lock_file, fcntl.LOCK_EX)

        ssh_base = [
            'sudo', '-u', nfa_user,
            'ssh', '-o', 'StrictHostKeyChecking=no',
            '-o', 'ConnectTimeout=10', '-o', 'BatchMode=yes', '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
            f'{ssh_user}@{device_ip}',
        ]
        running = subprocess.run(
            ssh_base + ["pgrep -f '[c]l-support'"],
            capture_output=True,
            text=True, errors='replace',
            timeout=15,
        )
        if running.returncode == 0:
            print(json.dumps({
                'success': False,
                'error': 'cl-support is already running on this device',
                'already_running': True,
            }))
            raise SystemExit(0)
        if running.returncode != 1:
            error = (running.stderr or running.stdout or
                     f'SSH process check exited with status {running.returncode}').strip()
            print(json.dumps({
                'success': False,
                'error': error[:200],
                'exit_code': running.returncode,
            }))
            raise SystemExit(0)

        remote_cmd = (
            'nohup sudo cl-support -M -T0 '
            '> /tmp/clsupport.log 2>&1 &'
        )
        result = subprocess.run(
            ssh_base + [remote_cmd],
            capture_output=True,
            text=True, errors='replace',
            timeout=15,
        )
        if result.returncode == 0:
            print(json.dumps({
                'success': True,
                'message': 'cl-support started in background'
            }))
        else:
            error = (result.stderr or result.stdout or
                     f'SSH exited with status {result.returncode}').strip()
            print(json.dumps({
                'success': False,
                'error': error[:200],
                'exit_code': result.returncode,
            }))
except subprocess.TimeoutExpired:
    print(json.dumps({'success': False, 'error': 'SSH launch timed out'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))

PYTHON_CLSUPPORT
        exit 0
        ;;
    check-telemetry-capability)
        # Check which devices support OTLP telemetry export
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_CHECK_TELEM'
import json
import subprocess
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

_devices_yaml_errors = []

import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target

def get_device_info(device, ansible_dir, nfa_conf):
    try:
        address, user = command_target(nfa_conf, ansible_dir, device, use_default_for_ini=True)
    except (OSError, ValueError) as exc:
        _devices_yaml_errors.append(str(exc))
        return None
    return {'ip': address, 'username': user} if address else None

def check_device(device, device_info, nfa_user):
    """Check if device supports telemetry export"""
    try:
        device_ip = device_info['ip']
        ssh_user = device_info['username']
        ssh_target = f"{ssh_user}@{device_ip}"
        ssh_cmd = [
            'sudo', '-u', nfa_user,
            'ssh',
            '-T',
            '-o', 'StrictHostKeyChecking=no',
            '-o', 'ConnectTimeout=10',
            '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
            ssh_target,
            'nv show system telemetry export 2>&1 | head -5'
        ]
        
        result = subprocess.run(ssh_cmd, capture_output=True, text=True, errors='replace', timeout=30)
        output = result.stdout + result.stderr

        # SSH-level failures (connection refused, auth failure, no route) exit
        # non-zero and must never be classified as 'supported': the capability
        # was not probed at all. The remote nv pipe ends in head, so a
        # reachable device always exits 0 and is judged on its output below.
        if result.returncode != 0:
            return {'device': device, 'status': 'error',
                    'detail': (result.stderr or result.stdout or
                               f'SSH exited with status {result.returncode}').strip()[:200]}
        # Check if export is supported
        if "'export' is not one of" in output or "Error:" in output:
            return {'device': device, 'status': 'unsupported', 'detail': 'telemetry export not supported'}
        else:
            return {'device': device, 'status': 'supported', 'detail': ''}

    except subprocess.TimeoutExpired:
        return {'device': device, 'status': 'error', 'detail': 'timeout'}
    except Exception as e:
        return {'device': device, 'status': 'error', 'detail': str(e)}

try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except:
    data = {}

devices = data.get('devices', [])

if not devices or not isinstance(devices, list):
    print(json.dumps({'success': False, 'error': 'Devices required'}))
    sys.exit()

# Same device-name validation the other SSH-reaching actions enforce
_device_name_re = os.environ.get('NFA_DEVICE_NAME_RE') or r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}'
for device in devices:
    if not isinstance(device, str) or not re.fullmatch(_device_name_re, device):
        print(json.dumps({'success': False, 'error': f'Invalid device name: {device}'}))
        sys.exit()

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))
try:
    max_workers = int(nfa_conf.get('TELEMETRY_MAX_PARALLEL', '25') or 25)
except ValueError:
    # A manual non-numeric conf edit must not kill the whole action
    max_workers = 25
max_workers = max(1, min(max_workers, 50))

supported = []
unsupported = []
errors = []

def emit(result):
    # Stream one NDJSON line per device as soon as its probe finishes so
    # nginx never times out waiting for the whole fabric to be checked.
    if result['status'] == 'supported':
        supported.append(result['device'])
    elif result['status'] == 'unsupported':
        unsupported.append(result['device'])
    else:
        errors.append(result['device'])
    sys.stdout.write(json.dumps(result) + '\n')
    sys.stdout.flush()

# Check all devices in parallel
with ThreadPoolExecutor(max_workers=max_workers) as executor:
    futures = {}
    for device in devices:
        device_info = get_device_info(device, ansible_dir, nfa_conf)
        if device_info is None:
            # Device not found in devices.yaml/inventory - capability unknown
            if _devices_yaml_errors:
                detail = _devices_yaml_errors[0]
            else:
                detail = 'Device not found in devices.yaml/inventory'
            emit({'device': device, 'status': 'error', 'detail': detail})
            continue
        future = executor.submit(check_device, device, device_info, nfa_user)
        futures[future] = device

    for future in as_completed(futures):
        emit(future.result())

print(json.dumps({
    'done': True,
    'supported': supported,
    'unsupported': unsupported,
    'errors': errors
}))

PYTHON_CHECK_TELEM
        exit 0
        ;;
    run-telemetry-commands)
        acquire_lock
        # Run telemetry commands on ALL devices in parallel
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_TELEMETRY'
import json
import subprocess
import re
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

_devices_yaml_errors = []

import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
    from files_by_hand import guard_shell
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
    from nfa.files_by_hand import guard_shell

def get_device_info(device, ansible_dir, nfa_conf):
    try:
        address, user = command_target(nfa_conf, ansible_dir, device, use_default_for_ini=True)
    except (OSError, ValueError) as exc:
        _devices_yaml_errors.append(str(exc))
        return None
    return {'ip': address, 'username': user} if address else None

# "ai-ethernet-stats" came with Cumulus Linux 5.14, and NVUE refuses a word it
# does not know. An older switch gets the other commands: every counter of its
# ports is in "interface-stats".
AI_STATS_COMMAND = re.compile(r'nv (?:un)?set system telemetry ai-ethernet-stats(?: .*)?')
WITHOUT_AI_STATS = 'without AI Ethernet Stats (Cumulus Linux 5.14 and later)'
RELEASE_CHECK = (
    "r=$(sed -n 's/^DISTRIB_RELEASE=[^0-9]*\\([0-9.]*\\).*/\\1/p' /etc/lsb-release 2>/dev/null); ai=yes; "
    "[ -z \"$r\" ] || [ \"$(printf '%s\\n' \"$r\" 5.14 | sort -V | head -n 1)\" = 5.14 ] || ai=no; "
)

def run_on_device(device, device_info, combined_cmd, nfa_user):
    """Run commands on a single device"""
    try:
        device_ip = device_info['ip']
        ssh_user = device_info['username']
        ssh_target = f"{ssh_user}@{device_ip}"
        ssh_cmd = [
            'sudo', '-u', nfa_user,
            'ssh',
            '-T',  # Disable pseudo-tty (avoids stty errors from .bashrc)
            '-o', 'StrictHostKeyChecking=no', 
            '-o', 'ConnectTimeout=30',
            '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
            ssh_target, 
            combined_cmd
        ]
        
        result = subprocess.run(ssh_cmd, capture_output=True, text=True, errors='replace', timeout=120)
        
        if result.returncode == 0:
            answer = {'device': device, 'success': True, 'output': result.stdout.strip()}
            if WITHOUT_AI_STATS in result.stdout:
                answer['note'] = WITHOUT_AI_STATS
            return answer
        else:
            return {'device': device, 'success': False, 'error': result.stderr.strip() or 'Command failed'}
    
    except subprocess.TimeoutExpired:
        return {'device': device, 'success': False, 'error': 'Timeout (120s)'}
    except Exception as e:
        return {'device': device, 'success': False, 'error': str(e)}

try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except:
    data = {}

devices = data.get('devices', [])
commands = data.get('commands', [])

# Support single device for backward compatibility
if not devices and data.get('device'):
    devices = [data.get('device')]

if not devices:
    print(json.dumps({'success': False, 'error': 'Devices required'}))
    sys.exit()

# Same device-name validation the other SSH-reaching actions enforce
_device_name_re = os.environ.get('NFA_DEVICE_NAME_RE') or r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}'
for device in devices:
    if not isinstance(device, str) or not re.fullmatch(_device_name_re, device):
        print(json.dumps({'success': False, 'error': f'Invalid device name: {device}'}))
        sys.exit()

if not commands:
    print(json.dumps({'success': False, 'error': 'Commands required'}))
    sys.exit()

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))
try:
    max_workers = int(nfa_conf.get('TELEMETRY_MAX_PARALLEL', '25') or 25)
except ValueError:
    # A manual non-numeric conf edit must not kill the whole action
    max_workers = 25
max_workers = max(1, min(max_workers, 50))

# Validate commands - only allow telemetry-related nv commands
allowed_prefixes = [
    'nv set system telemetry',
    'nv unset system telemetry',
    'nv config apply'
]
for cmd in commands:
    if any(ord(ch) < 32 for ch in cmd) or re.search(r'[;&|`\$<>]', cmd):
        print(json.dumps({'success': False, 'error': f'Unsafe telemetry command: {cmd}'}))
        sys.exit()
    if not any(cmd == prefix or cmd.startswith(prefix + ' ') for prefix in allowed_prefixes):
        print(json.dumps({'success': False, 'error': f'Only telemetry commands allowed: {cmd}'}))
        sys.exit()

# The device account is shared, so "nv config apply" would also apply whatever
# another operator staged on that switch. Refuse a device whose pending
# revision is not empty before staging anything ("[]"/"{}" count as empty),
# or cannot be read, and detach our own staged change when the sequence fails
# so that it does not block the next attempt. "nv config diff" exits 1 when
# it prints a difference (Cumulus Linux 5.18), so its output decides first;
# a non-zero status with nothing printed says nothing about the revision.
# And NVUE writes the interfaces and FRR from what it knows itself: over the
# files of a switch that is configured by hand or by ifupdown2 and FRR roles.
pending_guard = (
    guard_shell('apply', 'This switch is configured by files: {files}. NVUE would write over them, nothing was changed.') +
    "d=$(nv config diff); rc=$?; "
    "if [ -n \"$(printf %s \"$d\" | tr -d '[:space:][]{}')\" ]; then "
    "echo \"Pending un-applied NVUE changes on this switch, nothing was changed. "
    "Review them with 'nv config diff', then apply or 'nv config detach' them "
    "and retry.\" >&2; exit 3; fi; "
    "[ \"$rc\" -eq 0 ] || { echo \"Could not check this switch for pending "
    "NVUE changes ('nv config diff' failed), nothing was changed.\" >&2; exit 4; }"
)

# One destination does not replace another: a switch that NFA has given another address before would send to both.
# It leaves that one if it has it as NFA writes it, address and port. Somebody else may have a collector of his own
chosen = re.search(r'nv set system telemetry export otlp grpc destination (\S+) port \d+', '\n'.join(commands))
other_collector = ''
if chosen:
    address, *former = nfa_conf.get('TELEMETRY_COLLECTOR_IP', '').split(',')
    former.append(f"{address}:{nfa_conf.get('TELEMETRY_COLLECTOR_PORT', '4317')}")
    commands[:0] = [f"{{ ! nv config show -o commands | grep -cxF 'nv set system telemetry export otlp grpc destination {before} port {port}'"
                    f" >/dev/null || nv unset system telemetry export otlp grpc destination {before}; }}"
                    for before, port in re.findall(r'^([0-9.]+):([0-9]+)$', '\n'.join(former), re.M) if before != chosen[1]]
    # VRF, encryption and interval hold for every destination of a switch. One that sends to a collector of the
    # site, and never to NFA, keeps them
    ours = [chosen[1], *re.findall(r'^([0-9.]+)(?=:)', '\n'.join(former), re.M)]
    other_collector = (
        "sends_to=$(nv config show -o commands | sed -n 's/^nv set system telemetry export otlp grpc destination \\([^ ]*\\).*/\\1/p' | sort -u); "
        'if [ -n "$sends_to" ] && ! printf "%s\\n" "$sends_to" | grep -qxF ' + ' '.join(f'-e {address}' for address in dict.fromkeys(ours)) + '; then '
        'echo "This switch sends telemetry to $(echo $sends_to) already. Enable would change the VRF, the encryption and the interval '
        'of that too, nothing was changed. To send it to NFA as well: nv set system telemetry export otlp grpc destination '
        f'{chosen[1]}" >&2; exit 6; fi; '
    )

# Join commands with && to run sequentially on each device
release_check = ''
if any(AI_STATS_COMMAND.fullmatch(cmd) for cmd in commands):
    release_check = RELEASE_CHECK
    says_so = any(cmd.startswith('nv set system telemetry ai-ethernet-stats') for cmd in commands)
    commands = ['{ [ "$ai" = no ] || ' + cmd + '; }' if AI_STATS_COMMAND.fullmatch(cmd) else cmd
                for cmd in commands]
    if says_so:
        commands.append('{ [ "$ai" = yes ] || echo "' + WITHOUT_AI_STATS + '"; }')
combined_cmd = (
    pending_guard + '; ' + other_collector + release_check + '{ ' + ' && '.join(commands) + '; } || '
    '{ rc=$?; nv config detach >/dev/null 2>&1; exit $rc; }'
)

# Run on all devices in bounded parallelism
results = []
with ThreadPoolExecutor(max_workers=max_workers) as executor:
    futures = {}
    for device in devices:
        device_info = get_device_info(device, ansible_dir, nfa_conf)
        if device_info is None:
            if _devices_yaml_errors:
                result = {'device': device, 'success': False, 'error': _devices_yaml_errors[0]}
            else:
                result = {'device': device, 'success': False, 'error': 'Device not found in devices.yaml/inventory'}
            results.append(result)
            sys.stdout.write(json.dumps(result) + '\n')
            sys.stdout.flush()
            continue
        future = executor.submit(run_on_device, device, device_info, combined_cmd, nfa_user)
        futures[future] = device
    
    for future in as_completed(futures):
        result = future.result()
        results.append(result)
        # Stream result immediately
        sys.stdout.write(json.dumps(result) + '\n')
        sys.stdout.flush()

# Final summary
success_count = sum(1 for r in results if r['success'])
print(json.dumps({
    'complete': True,
    'total': len(devices),
    'success': success_count,
    'failed': len(devices) - success_count
}))

PYTHON_TELEMETRY
        exit 0
        ;;
    prometheus-query)
        # Query Prometheus instant query
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_PROM'
import json
import urllib.request
import urllib.parse
import os

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except:
    data = {}

query = data.get('query', '')
if not query:
    print(json.dumps({'success': False, 'error': 'Query required'}))
    exit()

nfa_conf = read_nfa_conf()
prometheus_url = nfa_conf.get('PROMETHEUS_URL', 'http://localhost:9090')

try:
    url = f"{prometheus_url}/api/v1/query?query={urllib.parse.quote(query)}"
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as resp:
        result = json.loads(resp.read().decode())
        if result.get('status') == 'success':
            print(json.dumps({'success': True, 'data': result.get('data', {})}))
        else:
            print(json.dumps({'success': False, 'error': result.get('error', 'Query failed')}))
except urllib.error.HTTPError as e:
    # What is wrong with the query stands in the answer of Prometheus.
    try:
        error = json.loads(e.read().decode()).get('error')
    except Exception:
        error = None
    print(json.dumps({'success': False, 'error': error or f'Prometheus answered HTTP {e.code}'}))
except urllib.error.URLError as e:
    print(json.dumps({'success': False, 'error': f'Connection error: {str(e)}'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))

PYTHON_PROM
        exit 0
        ;;
    prometheus-query-range)
        # Query Prometheus range query for time series
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_PROM_RANGE'
import json
import urllib.request
import urllib.parse
import os
import time

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

def parse_duration(duration_str):
    """Convert duration string like '15m', '1h', '24h' to seconds"""
    units = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400}
    if not duration_str:
        return 900  # Default 15 minutes
    unit = duration_str[-1]
    if unit in units:
        try:
            return int(duration_str[:-1]) * units[unit]
        except:
            return 900
    return 900

try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except:
    data = {}

query = data.get('query', '')
time_range = data.get('range', '15m')
step = data.get('step', '30s')

if not query:
    print(json.dumps({'success': False, 'error': 'Query required'}))
    exit()

nfa_conf = read_nfa_conf()
prometheus_url = nfa_conf.get('PROMETHEUS_URL', 'http://localhost:9090')

try:
    duration_seconds = parse_duration(time_range)
    end_time = time.time()
    start_time = end_time - duration_seconds
    
    params = {
        'query': query,
        'start': str(start_time),
        'end': str(end_time),
        'step': step
    }
    
    url = f"{prometheus_url}/api/v1/query_range?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode())
        if result.get('status') == 'success':
            print(json.dumps({'success': True, 'data': result.get('data', {}), 'end': end_time}))
        else:
            print(json.dumps({'success': False, 'error': result.get('error', 'Query failed')}))
except urllib.error.HTTPError as e:
    # What is wrong with the query stands in the answer of Prometheus.
    try:
        error = json.loads(e.read().decode()).get('error')
    except Exception:
        error = None
    print(json.dumps({'success': False, 'error': error or f'Prometheus answered HTTP {e.code}'}))
except urllib.error.URLError as e:
    print(json.dumps({'success': False, 'error': f'Connection error: {str(e)}'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))

PYTHON_PROM_RANGE
        exit 0
        ;;
    get-telemetry-config)
        # Return telemetry configuration and enabled status
        python3 << 'PYTHON_TELEM_CONFIG'
import json
import os
import re
import subprocess
import fcntl
import ipaddress

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

def check_stack_running(prometheus_url):
    """Check if telemetry Docker stack is running by querying Prometheus health endpoint"""
    try:
        import urllib.request
        req = urllib.request.Request(f"{prometheus_url.rstrip('/')}/-/healthy", method='GET')
        with urllib.request.urlopen(req, timeout=2) as response:
            return response.status == 200
    except:
        return False

def get_server_ips():
    """Get all non-loopback IPv4 addresses of this server"""
    import socket
    ips = []
    try:
        # Get all network interfaces
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith('127.'):
                ips.append(ip)
        # Also try getting IPs via ip command for more complete list
        result = subprocess.run(['ip', '-4', '-o', 'addr', 'show'], capture_output=True, text=True, timeout=5)
        for line in result.stdout.split('\n'):
            # "2: eth0    inet 192.0.2.5/24 brd ...". No switch can reach a
            # bridge of the Docker that runs the telemetry stack.
            parts = line.split()
            if len(parts) > 3 and parts[2] == 'inet':
                ip = parts[3].split('/')[0]
                if re.fullmatch(r'docker[0-9]+|br-[0-9a-f]{12}', parts[1]):
                    ips = [other for other in ips if other != ip]
                elif not ip.startswith('127.'):
                    ips.append(ip)
    except:
        pass
    return list(dict.fromkeys(ips))

def is_this_host(name):
    """Whether a name or address is one of this host or container: only such a one can be bound"""
    import socket
    try:
        for family, _, _, _, address in socket.getaddrinfo(name, None, type=socket.SOCK_DGRAM):
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                try:
                    probe.bind(address)
                    return True
                except OSError:
                    pass
    except (OSError, UnicodeError):
        pass
    return False

def in_own_network(address):
    """Whether an address belongs to a network that this host or container is in"""
    try:
        listed = subprocess.run(['ip', '-4', '-o', 'addr', 'show'], capture_output=True, text=True, timeout=5).stdout
        return any(ipaddress.ip_address(address) in ipaddress.ip_interface(line.split()[3]).network
                   for line in listed.splitlines())
    except Exception:
        return False

def get_device_mgmt_ips(conf):
    """Get management IPs from devices.yaml"""
    import yaml
    mgmt_ips = []
    
    # Get NFA_DIR from config
    nfa_dir = conf.get('NFA_DIR', '')
    
    devices_paths = []
    if nfa_dir:
        devices_paths.append(f"{nfa_dir}/devices.yaml")
    
    for path in devices_paths:
        if os.path.exists(path):
            try:
                with open(path, 'r') as f:
                    data = yaml.safe_load(f) or {}
                    # Format: devices: { "192.168.100.11": "hostname", ... }
                    devices = data.get('devices', {})
                    for ip_key in devices.keys():
                        # Keys are IP addresses
                        if isinstance(ip_key, str) and '.' in ip_key:
                            mgmt_ips.append(ip_key)
            except:
                pass
            break
    return mgmt_ips

def address_towards_switches(server_ips, device_ips):
    """The address this server has for the switches: the one its packets to them carry"""
    for device_ip in device_ips[:5]:
        try:
            route = subprocess.run(['ip', '-4', 'route', 'get', device_ip], capture_output=True, text=True, timeout=5).stdout.split()
            if route[route.index('src') + 1] in server_ips:
                return route[route.index('src') + 1]
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            pass
    return server_ips[0] if server_ips else ''

nfa_conf = read_nfa_conf()
prometheus_url = nfa_conf.get('PROMETHEUS_URL', 'http://localhost:9090')
telemetry_enabled = nfa_conf.get('TELEMETRY_ENABLED', 'false').lower() == 'true'
collector_ip = nfa_conf.get('TELEMETRY_COLLECTOR_IP', '').split(',')[0]     # behind it: those before, see save-telemetry-config
collector_port = nfa_conf.get('TELEMETRY_COLLECTOR_PORT', '4317')
collector_vrf = nfa_conf.get('TELEMETRY_COLLECTOR_VRF', 'mgmt')
stack_running = check_stack_running(prometheus_url)

# Get server IPs and find best match
server_ips = get_server_ips()
if os.path.exists('/.dockerenv'):
    # With the network of the host, Prometheus is at an address of this
    # container. Otherwise its addresses are those of a bridge, which no
    # switch can reach: the stack is on the Docker host, at the address that
    # was set for it or at the one of its Prometheus. An earlier version could
    # save an address of the container.
    from urllib.parse import urlsplit
    try:
        stack_host = urlsplit(prometheus_url).hostname or 'localhost'
    except ValueError:
        stack_host = 'localhost'
    if not is_this_host(stack_host):
        saved = collector_ip if collector_ip and not in_own_network(collector_ip) else ''
        numeric = stack_host if re.fullmatch(r'[0-9]+(\.[0-9]+){3}', stack_host) else ''
        server_ips = list(dict.fromkeys(ip for ip in (saved, numeric) if ip))
device_ips = get_device_mgmt_ips(nfa_conf)
# A saved address that this server no longer has is not one to suggest.
suggested_ip = collector_ip if collector_ip in server_ips else address_towards_switches(server_ips, device_ips)

print(json.dumps({
    'success': True,
    'prometheus_url': prometheus_url,
    'telemetry_enabled': telemetry_enabled,
    'collector_ip': collector_ip,
    'collector_port': collector_port,
    'collector_vrf': collector_vrf,
    'stack_running': stack_running,
    'server_ips': server_ips,
    'suggested_ip': suggested_ip,
    'docker': os.path.exists('/.dockerenv')
}))

PYTHON_TELEM_CONFIG
        exit 0
        ;;
    get-active-telemetry-devices)
        # Get list of devices actively sending telemetry to Prometheus
        python3 << 'PYTHON_ACTIVE_DEVICES'
import json
import os
import urllib.request
import urllib.parse

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

try:
    # Query Prometheus for active devices (honor PROMETHEUS_URL like the
    # prometheus-query/-range actions instead of hardcoding localhost)
    nfa_conf = read_nfa_conf()
    prometheus_url = nfa_conf.get('PROMETHEUS_URL', 'http://localhost:9090')
    query = 'count by (net_host_name) ({__name__=~"cumulus_nvswitch_interface_(if_out_octets|oper_state|performance_marked_packets)"})'
    url = f"{prometheus_url.rstrip('/')}/api/v1/query?query={urllib.parse.quote(query)}"
    
    req = urllib.request.Request(url, method='GET')
    req.add_header('Accept', 'application/json')
    
    with urllib.request.urlopen(req, timeout=5) as response:
        data = json.loads(response.read().decode())
        
        if data.get('status') == 'success' and data.get('data', {}).get('result'):
            devices = sorted([
                r['metric']['net_host_name'] 
                for r in data['data']['result'] 
                if r.get('metric', {}).get('net_host_name')
            ])
        else:
            devices = []
    import time
    day = f"{prometheus_url.rstrip('/')}/api/v1/label/net_host_name/values?start={int(time.time()) - 86400}"
    with urllib.request.urlopen(day, timeout=5) as response:
        known = json.loads(response.read().decode()).get('data') or []
    print(json.dumps({'success': True, 'devices': devices, 'silent': sorted(set(known) - set(devices))}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e), 'devices': []}))

PYTHON_ACTIVE_DEVICES
        exit 0
        ;;
    save-telemetry-config)
        # Save telemetry collector config (called when enabling telemetry)
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_SAVE_TELEM'
import importlib.util
import ipaddress
import json
import os
import re


def load_config_writer():
    helper = os.environ.get(
        'NFA_CONFIG_WRITE_HELPER', '/var/www/html/nfa_config_write.py'
    )
    if not os.path.isfile(helper):
        raise RuntimeError('configuration write helper is not installed')
    spec = importlib.util.spec_from_file_location('nfa_config_write', helper)
    if spec is None or spec.loader is None:
        raise RuntimeError('configuration write helper cannot be loaded')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except:
    data = {}

collector_ip = data.get('collector_ip', '')
collector_port = data.get('collector_port', '4317')
collector_vrf = data.get('collector_vrf', 'mgmt')

# Scalar fields must be text before calling str methods on them (a JSON
# number/list/null would otherwise raise and return an empty body)
if not isinstance(collector_ip, str) or not collector_ip:
    print(json.dumps({'success': False, 'error': 'Collector IP required'}))
    exit()
try:
    ipaddress.ip_address(collector_ip)
except ValueError:
    print(json.dumps({'success': False, 'error': 'Invalid collector IP'}))
    exit()
if not isinstance(collector_port, (str, int)) or isinstance(collector_port, bool) \
        or not str(collector_port).isdigit() or not (1 <= int(collector_port) <= 65535):
    print(json.dumps({'success': False, 'error': 'Invalid collector port'}))
    exit()
if not isinstance(collector_vrf, str) or not collector_vrf.replace('-', '').replace('_', '').isalnum():
    print(json.dumps({'success': False, 'error': 'Invalid collector VRF'}))
    exit()

# Merge into the latest generation only after taking the shared config lock.
config_updates = {
    'TELEMETRY_COLLECTOR_IP': collector_ip,
    'TELEMETRY_COLLECTOR_PORT': collector_port,
    'TELEMETRY_COLLECTOR_VRF': collector_vrf,
}

try:
    writer = load_config_writer()
    # NEW,OLD:PORT: a run tells the switches that were chosen for it, and the others go on sending to the
    # address before. It stays behind the new one, for the run that tells them (run-telemetry-commands)
    saved = dict(re.findall(r'''^TELEMETRY_COLLECTOR_(IP|PORT)=["']?([0-9A-Fa-f.:,]+)''', writer.read_nfa_config()['content'], re.M))
    address, *former = saved.get('IP', '').split(',')
    former.insert(0, f"{address}:{saved.get('PORT', 4317)}")
    config_updates['TELEMETRY_COLLECTOR_IP'] = ','.join([collector_ip, *(
        before for before in dict.fromkeys(former) if re.fullmatch('[0-9.]+:[0-9]+', before) and before != f'{collector_ip}:{collector_port}')])
    writer.update_nfa_config(config_updates, quote_values=True)
    print(json.dumps({'success': True}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))

PYTHON_SAVE_TELEM
        exit 0
        ;;
    start-telemetry-stack)
        no_stack_beside
        # Start Docker telemetry stack (docker-compose up -d)
        python3 << 'PYTHON_START_STACK'
import json
import os
import subprocess

# Read NFA_DIR from config
nfa_dir = None
try:
    with open('/etc/nfa.conf', 'r') as f:
        for line in f:
            if line.startswith('NFA_DIR='):
                nfa_dir = line.split('=', 1)[1].replace('\t', ' ').split(' #')[0].strip().strip('"\'')     # without a comment behind it
                break
except:
    pass

if not nfa_dir:
    print(json.dumps({'success': False, 'error': 'NFA_DIR not configured in /etc/nfa.conf', 'installed': False}))
    exit()

telemetry_dir = f"{nfa_dir}/telemetry"

if not os.path.exists(f"{telemetry_dir}/docker-compose.yaml"):
    print(json.dumps({'success': False, 'error': 'Telemetry stack not installed', 'installed': False}))
    exit()

# No 'already running' pre-check: docker-compose v1 'ps -q' also lists
# exited containers (stop-telemetry-stack uses 'stop'), so a stopped stack
# looked 'already running' and could never be restarted from the UI.
# 'up -d' is idempotent and restarts stopped containers.

# Start the stack - try docker compose first, then docker-compose
success = False
last_error = ''

for cmd in [['docker', 'compose', 'up', '-d'], ['docker-compose', 'up', '-d']]:
    try:
        result = subprocess.run(
            cmd,
            cwd=telemetry_dir,
            capture_output=True,
            text=True,
            timeout=120
        )
        if result.returncode == 0:
            print(json.dumps({'success': True, 'message': 'Stack started'}))
            success = True
            break
        else:
            last_error = result.stderr
    except FileNotFoundError:
        continue
    except subprocess.TimeoutExpired:
        print(json.dumps({'success': False, 'error': 'Timeout starting stack'}))
        exit()
    except Exception as e:
        last_error = str(e)

if not success:
    print(json.dumps({'success': False, 'error': last_error or 'Could not start stack'}))

PYTHON_START_STACK
        exit 0
        ;;
    stop-telemetry-stack)
        no_stack_beside
        # Stop Docker telemetry stack (docker-compose stop)
        python3 << 'PYTHON_STOP_STACK'
import json
import os
import subprocess

# Read NFA_DIR from config
nfa_dir = None
try:
    with open('/etc/nfa.conf', 'r') as f:
        for line in f:
            if line.startswith('NFA_DIR='):
                nfa_dir = line.split('=', 1)[1].replace('\t', ' ').split(' #')[0].strip().strip('"\'')     # without a comment behind it
                break
except:
    pass

if not nfa_dir:
    print(json.dumps({'success': False, 'error': 'NFA_DIR not configured'}))
    exit()

telemetry_dir = f"{nfa_dir}/telemetry"

if not os.path.exists(f"{telemetry_dir}/docker-compose.yaml"):
    print(json.dumps({'success': False, 'error': 'Telemetry stack not found'}))
    exit()

# Try docker compose (newer syntax) first, then docker-compose
success = False
last_error = ''

for cmd in [['docker', 'compose', 'stop'], ['docker-compose', 'stop']]:
    try:
        result = subprocess.run(
            cmd,
            cwd=telemetry_dir,
            capture_output=True,
            text=True,
            timeout=60
        )
        if result.returncode == 0:
            print(json.dumps({'success': True, 'message': 'Stack stopped'}))
            success = True
            break
        else:
            last_error = result.stderr
    except FileNotFoundError:
        continue
    except subprocess.TimeoutExpired:
        print(json.dumps({'success': False, 'error': 'Timeout stopping stack'}))
        exit()
    except Exception as e:
        last_error = str(e)

if not success:
    print(json.dumps({'success': False, 'error': last_error or 'Could not stop stack'}))

PYTHON_STOP_STACK
        exit 0
        ;;
    remove-telemetry-stack)
        no_stack_beside
        # Remove Docker telemetry stack (down -v: containers + volumes) + mark disabled
        python3 << 'PYTHON_REMOVE_STACK'
import importlib.util
import json
import os
import subprocess


def load_config_helper():
    helper = os.environ.get(
        'NFA_CONFIG_WRITE_HELPER', '/var/www/html/nfa_config_write.py'
    )
    if not os.path.isfile(helper):
        raise RuntimeError('configuration write helper is not installed')
    spec = importlib.util.spec_from_file_location('nfa_config_write', helper)
    if spec is None or spec.loader is None:
        raise RuntimeError('configuration write helper cannot be loaded')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.read_nfa_config, module.update_nfa_config

conf_lines = []
nfa_dir = None
try:
    read_config, update_config = load_config_helper()
    conf_lines = read_config()['content'].splitlines(keepends=True)
    for line in conf_lines:
        if line.startswith('NFA_DIR='):
            nfa_dir = line.split('=', 1)[1].replace('\t', ' ').split(' #')[0].strip().strip('"\'')     # without a comment behind it
            break
except Exception as exc:
    print(json.dumps({
        'success': False,
        'error': f'Cannot safely read NFA configuration: {exc}',
    }))
    exit()

if not nfa_dir:
    print(json.dumps({'success': False, 'error': 'NFA_DIR not configured'}))
    exit()

telemetry_dir = f"{nfa_dir}/telemetry"
removed = False
last_error = ''

if os.path.exists(f"{telemetry_dir}/docker-compose.yaml"):
    for cmd in [['docker', 'compose', 'down', '-v'], ['docker-compose', 'down', '-v']]:
        try:
            result = subprocess.run(cmd, cwd=telemetry_dir, capture_output=True, text=True, timeout=120)
            if result.returncode == 0:
                removed = True
                break
            last_error = result.stderr
        except FileNotFoundError:
            continue
        except subprocess.TimeoutExpired:
            print(json.dumps({'success': False, 'error': 'Timeout removing stack'}))
            exit()
        except Exception as e:
            last_error = str(e)
else:
    last_error = 'Telemetry stack files not found'

# Mark telemetry disabled with the same lock/atomic writer as every other web
# config update.  A legacy direct-file mount is rejected without touching it.
# Not while the stack is still there: the page would be closed, and with it the way to disable the switches
config_warning = ''
try:
    if removed:
        update_config({'TELEMETRY_ENABLED': 'false'}, quote_values=True)
except Exception as exc:
    config_warning = f'Telemetry stack state changed, but config was not changed: {exc}'

if removed:
    response = {
        'success': True,
        'message': 'Collector stack removed (containers + stored metrics)',
        'config_saved': not bool(config_warning),
    }
    if config_warning:
        response['warning'] = config_warning
    print(json.dumps(response))
else:
    response = {'success': False, 'error': last_error or 'Could not remove stack'}
    if config_warning:
        response['warning'] = config_warning
    print(json.dumps(response))
PYTHON_REMOVE_STACK
        exit 0
        ;;
    get-telemetry-disable-commands)
        # Generate specific unset commands based on saved config
        python3 << 'PYTHON_DISABLE_CMDS'
import json
import os

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

nfa_conf = read_nfa_conf()
collector_ip = nfa_conf.get('TELEMETRY_COLLECTOR_IP', '').split(',')[0]
collector_port = nfa_conf.get('TELEMETRY_COLLECTOR_PORT', '4317')

if not collector_ip:
    # No saved config, use generic unset (with warning)
    print(json.dumps({
        'success': True,
        'warning': 'No saved collector IP. This will remove ALL telemetry config.',
        'commands': [
            'nv unset system telemetry',
            'nv config apply -y'
        ]
    }))
    exit()

# Specific unset commands - only remove what we configured
commands = [
    'nv unset system telemetry ai-ethernet-stats',
    'nv unset system telemetry interface-stats', 
    f'nv unset system telemetry export otlp grpc destination {collector_ip}',
    'nv unset system telemetry export otlp grpc insecure',
    'nv unset system telemetry export otlp state',
    'nv unset system telemetry export vrf',
    'nv config apply -y'
]

print(json.dumps({
    'success': True,
    'collector_ip': collector_ip,
    'commands': commands
}))

PYTHON_DISABLE_CMDS
        exit 0
        ;;
    start-live-capture)
        # Start live tcpdump capture in background, return output file path
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_LIVE'
import json
import subprocess
import re
import os
import time
import hashlib
import secrets
import shlex

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

def fail(message, **extra):
    response = {'success': False, 'error': message}
    response.update(extra)
    print(json.dumps(response))
    raise SystemExit(0)


def parse_bounded_integer(value, field, minimum, maximum):
    if isinstance(value, bool):
        fail(f'{field} must be an integer')
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        if (
            len(value) > len(str(maximum))
            or re.fullmatch(r'(?:0|[1-9][0-9]*)', value) is None
        ):
            fail(f'{field} must be an integer')
        parsed = int(value)
    else:
        fail(f'{field} must be an integer')
    if not minimum <= parsed <= maximum:
        fail(f'{field} must be between {minimum} and {maximum}')
    return parsed


def safe_device_component(value):
    component = re.sub(r'[^A-Za-z0-9-]', '_', value)
    if len(component) > 80:
        digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]
        component = f'{component[:64]}_{digest}'
    return component


try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except (TypeError, ValueError, json.JSONDecodeError):
    fail('Invalid JSON body')
if not isinstance(data, dict):
    fail('JSON body must be an object')

device = data.get('device', '')
iface = data.get('interface', 'any')
filter_expr = data.get('filter', '')

if not isinstance(device, str):
    fail('Device must be text')
device = device.strip()
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    fail('Invalid device name format')

if not isinstance(iface, str) or not re.fullmatch(
    r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}', iface
):
    fail('Invalid interface name')

duration = parse_bounded_integer(data.get('duration', 30), 'Duration', 1, 300)
count = parse_bounded_integer(data.get('count', 1000), 'Count', 0, 999999)

if not isinstance(filter_expr, str):
    fail('Filter must be text')
if any(ord(char) < 32 or ord(char) == 127 for char in filter_expr):
    fail('Invalid filter expression')
filter_expr = filter_expr.strip()
filter_tokens = []
if filter_expr:
    if (
        len(filter_expr) > 256
        or not re.fullmatch(r'[A-Za-z0-9_.:/()\[\] -]+', filter_expr)
    ):
        fail('Invalid filter expression')
    filter_tokens = re.findall(r'[()]|[^() ]+', filter_expr)
    if len(filter_tokens) > 64:
        fail('Filter expression is too complex')
    depth = 0
    for token in filter_tokens:
        if token == '(':
            depth += 1
        elif token == ')':
            depth -= 1
            if depth < 0:
                fail('Invalid filter expression')
        elif token.startswith('-') or not re.fullmatch(
            r'[A-Za-z0-9_.:/\[\]-]+', token
        ):
            fail('Invalid filter expression')
    if depth != 0:
        fail('Invalid filter expression')

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))

# Get device IP and username from devices.yaml -> Ansible inventory fallback
device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found in devices.yaml or inventory'}))
    exit()

# Generate a collision-resistant output file with a shell-safe device component.
timestamp = time.strftime('%Y%m%d-%H%M%S')
safe_device = safe_device_component(device)
output_file = f'/tmp/live_{safe_device}_{timestamp}_{secrets.token_hex(6)}.txt'

# Build tcpdump command
cmd_parts = ['sudo', 'timeout', str(duration), 'tcpdump', '-l', '-i', iface, '-nnnn', '-vvv']
if count:
    cmd_parts.extend(['-c', str(count)])
cmd_parts.extend(filter_tokens)

# Quote every field before it reaches the remote shell. The outer shell remains
# necessary for backgrounding and redirection, but request data is argv data.
tcpdump_cmd = shlex.join(cmd_parts)
capture_worker = shlex.join(['setsid', 'sh', '-c', tcpdump_cmd])
remote_capture = (
    'child_pid=; '
    'terminate_child() { '
    'if [ -n "$child_pid" ]; then '
    'kill -TERM -- "-${child_pid}" 2>/dev/null; '
    'fi; exit 143; }; '
    'trap terminate_child TERM INT; '
    f'{capture_worker} > {shlex.quote(output_file)} 2>&1 & '
    'child_pid=$!; wait "$child_pid"; status=$?; '
    'trap - TERM INT; exit "$status"'
)
# Sweep leftover live/tail/pcap temp files older than 60 min before launching.
# A closed browser tab otherwise leaks these on the switch tmpfs (RAM) forever.
sweep_cmd = (
    "sudo -n find /tmp -maxdepth 1 -regextype posix-extended -regex "
    # With the time and the random end of a name that NFA gives: somebody else has a capture_before.pcap
    "'/tmp/(live|tail|capture)_.*_[0-9]{8}-[0-9]{6}_[0-9a-f]{12}[.](txt|pcap|pcap[.]err)' "
    "-mmin +60 -delete >/dev/null 2>&1; "
)
remote_cmd = (
    sweep_cmd +
    f'nohup sh -c {shlex.quote(remote_capture)} '
    f'{shlex.quote(output_file)} > /dev/null 2>&1 & echo $!'
)

ssh_command = [
    'sudo', '-u', nfa_user,
    'ssh', '-o', 'StrictHostKeyChecking=no', '-o', 'ConnectTimeout=10', '-o', 'BatchMode=yes',
    '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
    f'{ssh_user}@{device_ip}',
    remote_cmd
]

try:
    result = subprocess.run(
        ssh_command, capture_output=True, text=True, errors='replace', timeout=15
    )
except subprocess.TimeoutExpired:
    fail('SSH launch timed out')
except Exception as exc:
    fail(str(exc))

if result.returncode != 0:
    error = (result.stderr or result.stdout or
             f'SSH exited with status {result.returncode}').strip()
    fail(error[:200], exit_code=result.returncode)

pid = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ''
if re.fullmatch(r'[1-9][0-9]{0,19}', pid) is None:
    fail('Remote launch did not return a valid PID')
print(json.dumps({
    'success': True,
    'output_file': output_file,
    'pid': pid,
    'device': device,
    'duration': duration
}))

PYTHON_LIVE
        exit 0
        ;;
    start-log-tail)
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_TAIL'
import json
import subprocess
import re
import os
import time
import hashlib
import secrets
import shlex

def read_nfa_conf():
    import re, shlex
    conf = {}
    for conf_path in ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

def fail(message, **extra):
    response = {'success': False, 'error': message}
    response.update(extra)
    print(json.dumps(response))
    raise SystemExit(0)


def parse_bounded_integer(value, field, minimum, maximum):
    if isinstance(value, bool):
        fail(f'{field} must be an integer')
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        if (
            len(value) > len(str(maximum))
            or re.fullmatch(r'(?:0|[1-9][0-9]*)', value) is None
        ):
            fail(f'{field} must be an integer')
        parsed = int(value)
    else:
        fail(f'{field} must be an integer')
    if not minimum <= parsed <= maximum:
        fail(f'{field} must be between {minimum} and {maximum}')
    return parsed


def safe_device_component(value):
    component = re.sub(r'[^A-Za-z0-9-]', '_', value)
    if len(component) > 80:
        digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]
        component = f'{component[:64]}_{digest}'
    return component


try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except (TypeError, ValueError, json.JSONDecodeError):
    fail('Invalid JSON body')
if not isinstance(data, dict):
    fail('JSON body must be an object')

device = data.get('device', '')
severity = data.get('severity', 'all')
keyword = data.get('keyword', '')

if not isinstance(device, str):
    fail('Device must be text')
device = device.strip()
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    fail('Invalid device name format')

if not isinstance(severity, str) or severity not in {
    'all', 'critical', 'error', 'warning', 'info'
}:
    fail('Invalid severity')

if not isinstance(keyword, str):
    fail('Keyword must be text')
if any(ord(char) < 32 or ord(char) == 127 for char in keyword):
    fail('Invalid keyword')
keyword = keyword.strip()
if keyword and (
    len(keyword) > 128
    or re.fullmatch(r'[A-Za-z0-9 _.:/@%+,\-\[\]()]+', keyword) is None
):
    fail('Invalid keyword')

duration = parse_bounded_integer(data.get('duration', 60), 'Duration', 1, 300)

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))
nfa_dir = nfa_conf.get('NFA_DIR', os.path.expanduser('~/nfa'))

device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found'}))
    exit()

timestamp = time.strftime('%Y%m%d-%H%M%S')
safe_device = safe_device_component(device)
output_file = f'/tmp/tail_{safe_device}_{timestamp}_{secrets.token_hex(6)}.txt'

priority_map = {'critical': '0..2', 'error': '0..3', 'warning': '0..4', 'info': '0..6'}
journal_parts = [
    'sudo', 'timeout', str(duration), 'stdbuf', '-oL',
    'journalctl', '-f', '--no-pager'
]
if severity != 'all':
    journal_parts.extend(['-p', priority_map[severity]])
journal_cmd = shlex.join(journal_parts)
if keyword:
    journal_cmd += ' | ' + shlex.join([
        'stdbuf', '-oL', 'grep', '--line-buffered', '-F', '-i', '--', keyword
    ])

tail_worker = shlex.join(['setsid', 'sh', '-c', journal_cmd])
remote_tail = (
    'child_pid=; '
    'terminate_child() { '
    'if [ -n "$child_pid" ]; then '
    'kill -TERM -- "-${child_pid}" 2>/dev/null; '
    'fi; exit 143; }; '
    'trap terminate_child TERM INT; '
    f'{tail_worker} > {shlex.quote(output_file)} 2>&1 & '
    'child_pid=$!; wait "$child_pid"; status=$?; '
    'trap - TERM INT; exit "$status"'
)
# Sweep leftover live/tail/pcap temp files older than 60 min before launching.
# A closed browser tab otherwise leaks these on the switch tmpfs (RAM) forever.
sweep_cmd = (
    "sudo -n find /tmp -maxdepth 1 -regextype posix-extended -regex "
    # With the time and the random end of a name that NFA gives: somebody else has a capture_before.pcap
    "'/tmp/(live|tail|capture)_.*_[0-9]{8}-[0-9]{6}_[0-9a-f]{12}[.](txt|pcap|pcap[.]err)' "
    "-mmin +60 -delete >/dev/null 2>&1; "
)
remote_cmd = (
    sweep_cmd +
    f'nohup sh -c {shlex.quote(remote_tail)} '
    f'{shlex.quote(output_file)} > /dev/null 2>&1 & echo $!'
)

ssh_command = [
    'sudo', '-u', nfa_user,
    'ssh', '-o', 'StrictHostKeyChecking=no', '-o', 'ConnectTimeout=10', '-o', 'BatchMode=yes',
    '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
    f'{ssh_user}@{device_ip}',
    remote_cmd
]

try:
    result = subprocess.run(
        ssh_command, capture_output=True, text=True, errors='replace', timeout=15
    )
except subprocess.TimeoutExpired:
    fail('SSH launch timed out')
except Exception as exc:
    fail(str(exc))

if result.returncode != 0:
    error = (result.stderr or result.stdout or
             f'SSH exited with status {result.returncode}').strip()
    fail(error[:200], exit_code=result.returncode)

pid = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ''
if re.fullmatch(r'[1-9][0-9]{0,19}', pid) is None:
    fail('Remote launch did not return a valid PID')
print(json.dumps({
    'success': True,
    'output_file': output_file,
    'pid': pid,
    'device': device,
    'duration': duration
}))

PYTHON_TAIL
        exit 0
        ;;
    start-pcap)
        # Start a background tcpdump PCAP capture and return immediately with the
        # pcap path + poll token. This mirrors start-live-capture so a capture of
        # any duration survives the 60s fastcgi_read_timeout (the synchronous
        # run-device-command path orphaned tcpdump for Duration >= 1 min).
        read_post_body
        export POST_DATA

        python3 << 'PYTHON_PCAP'
import json
import subprocess
import re
import os
import time
import hashlib
import secrets
import shlex

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

def fail(message, **extra):
    response = {'success': False, 'error': message}
    response.update(extra)
    print(json.dumps(response))
    raise SystemExit(0)


def parse_bounded_integer(value, field, minimum, maximum):
    if isinstance(value, bool):
        fail(f'{field} must be an integer')
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        if (
            len(value) > len(str(maximum))
            or re.fullmatch(r'(?:0|[1-9][0-9]*)', value) is None
        ):
            fail(f'{field} must be an integer')
        parsed = int(value)
    else:
        fail(f'{field} must be an integer')
    if not minimum <= parsed <= maximum:
        fail(f'{field} must be between {minimum} and {maximum}')
    return parsed


try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except (TypeError, ValueError, json.JSONDecodeError):
    fail('Invalid JSON body')
if not isinstance(data, dict):
    fail('JSON body must be an object')

device = data.get('device', '')
iface = data.get('interface', 'any')
filter_expr = data.get('filter', '')

if not isinstance(device, str):
    fail('Device must be text')
device = device.strip()
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    fail('Invalid device name format')

# Interface charset stays strict so the pcap path stays cleanup-whitelist safe.
if not isinstance(iface, str) or not re.fullmatch(
    r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}', iface
):
    fail('Invalid interface name')

duration = parse_bounded_integer(data.get('duration', 30), 'Duration', 1, 300)
count = parse_bounded_integer(data.get('count', 0), 'Count', 0, 999999)

if not isinstance(filter_expr, str):
    fail('Filter must be text')
if any(ord(char) < 32 or ord(char) == 127 for char in filter_expr):
    fail('Invalid filter expression')
filter_expr = filter_expr.strip()
filter_tokens = []
if filter_expr:
    if (
        len(filter_expr) > 256
        or not re.fullmatch(r'[A-Za-z0-9_.:/()\[\] -]+', filter_expr)
    ):
        fail('Invalid filter expression')
    filter_tokens = re.findall(r'[()]|[^() ]+', filter_expr)
    if len(filter_tokens) > 64:
        fail('Filter expression is too complex')
    depth = 0
    for token in filter_tokens:
        if token == '(':
            depth += 1
        elif token == ')':
            depth -= 1
            if depth < 0:
                fail('Invalid filter expression')
        elif token.startswith('-') or not re.fullmatch(
            r'[A-Za-z0-9_.:/\[\]-]+', token
        ):
            fail('Invalid filter expression')
    if depth != 0:
        fail('Invalid filter expression')

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))

device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found in devices.yaml or inventory'}))
    exit()

# The pcap name uses the full sanitized hostname so the existing device-bound
# Stop (pkill/rm) and download-file whitelist recognize it unchanged.
timestamp = time.strftime('%Y%m%d-%H%M%S')
capture_device = re.sub(r'[^A-Za-z0-9-]', '_', device)
pcap_file = f'/tmp/capture_{capture_device}_{timestamp}_{secrets.token_hex(6)}.pcap'

cmd_parts = ['sudo', 'timeout', str(duration), 'tcpdump', '-U', '-i', iface,
             '-nnnn', '-w', pcap_file]
if count:
    cmd_parts.extend(['-c', str(count)])
cmd_parts.extend(filter_tokens)

tcpdump_cmd = shlex.join(cmd_parts)
capture_worker = shlex.join(['setsid', 'sh', '-c', tcpdump_cmd])
# tcpdump writes the pcap through -w; keep its own stdout/stderr off that file.
remote_capture = (
    'child_pid=; '
    'terminate_child() { '
    'if [ -n "$child_pid" ]; then '
    'kill -TERM -- "-${child_pid}" 2>/dev/null; '
    'fi; exit 143; }; '
    'trap terminate_child TERM INT; '
    # Keep tcpdump's stderr so pcap-status can surface a start failure
    # (bad interface/filter) instead of reporting an empty "success".
    f'{capture_worker} > /dev/null 2> {shlex.quote(pcap_file + ".err")} & '
    'child_pid=$!; wait "$child_pid"; status=$?; '
    'trap - TERM INT; exit "$status"'
)
# Sweep leftover live/tail/pcap temp files older than 60 min before launching.
sweep_cmd = (
    "sudo -n find /tmp -maxdepth 1 -regextype posix-extended -regex "
    # With the time and the random end of a name that NFA gives: somebody else has a capture_before.pcap
    "'/tmp/(live|tail|capture)_.*_[0-9]{8}-[0-9]{6}_[0-9a-f]{12}[.](txt|pcap|pcap[.]err)' "
    "-mmin +60 -delete >/dev/null 2>&1; "
)
remote_cmd = (
    sweep_cmd +
    f'nohup sh -c {shlex.quote(remote_capture)} '
    f'{shlex.quote(pcap_file)} > /dev/null 2>&1 & echo $!'
)

ssh_command = [
    'sudo', '-u', nfa_user,
    'ssh', '-o', 'StrictHostKeyChecking=no', '-o', 'ConnectTimeout=10', '-o', 'BatchMode=yes',
    '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
    f'{ssh_user}@{device_ip}',
    remote_cmd
]

try:
    result = subprocess.run(
        ssh_command, capture_output=True, text=True, errors='replace', timeout=15
    )
except subprocess.TimeoutExpired:
    fail('SSH launch timed out')
except Exception as exc:
    fail(str(exc))

if result.returncode != 0:
    error = (result.stderr or result.stdout or
             f'SSH exited with status {result.returncode}').strip()
    fail(error[:200], exit_code=result.returncode)

pid = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ''
if re.fullmatch(r'[1-9][0-9]{0,19}', pid) is None:
    fail('Remote launch did not return a valid PID')
print(json.dumps({
    'success': True,
    'pcap_file': pcap_file,
    'pid': pid,
    'device': device,
    'duration': duration
}))

PYTHON_PCAP
        exit 0
        ;;
    pcap-status)
        # Poll a background PCAP capture: report running/finished and file size
        # so the client can enable Download once tcpdump has exited.
        read_post_body
        export POST_DATA

        python3 << 'PYTHON_PCAP_STATUS'
import json
import subprocess
import re
import os
import shlex

def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

def fail(message, **extra):
    response = {'success': False, 'error': message}
    response.update(extra)
    print(json.dumps(response))
    raise SystemExit(0)


try:
    data = json.loads(os.environ.get('POST_DATA', '{}'))
except (TypeError, ValueError, json.JSONDecodeError):
    fail('Invalid JSON body')
if not isinstance(data, dict):
    fail('JSON body must be an object')

device = data.get('device', '')
pcap_file = data.get('pcap_file', '')

if not isinstance(device, str):
    fail('Device must be text')
device = device.strip()
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    fail('Invalid device name format')

if not isinstance(pcap_file, str):
    fail('PCAP path must be text')
pcap_file = pcap_file.strip()
if (
    '..' in pcap_file
    or re.fullmatch(r'/tmp/capture_[A-Za-z0-9_.:-]{1,220}\.pcap', pcap_file) is None
):
    fail('Invalid PCAP path')

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))
nfa_dir = nfa_conf.get('NFA_DIR', os.path.expanduser('~/nfa'))

device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found'}))
    exit()

# Bracket the leading '/' and the dots so pgrep -f does not match its own
# argument text, matching only the live tcpdump/worker processes.
process_pattern = '[/]' + pcap_file[1:].replace('.', '[.]')
# The remote shell carries this whole line as its own arguments, so the files
# are named without /tmp: with the full path in it pgrep found that shell, and
# no capture ever ended.
pcap_name = pcap_file[len('/tmp/'):]
remote_status = (
    'cd /tmp; st=DONE; '
    f'if sudo pgrep -f {shlex.quote(process_pattern)} >/dev/null 2>&1; '
    'then st=RUNNING; fi; '
    f'sz=$(stat -c %s {shlex.quote(pcap_name)} 2>/dev/null || echo 0); '
    # tcpdump's saved stderr, base64 on the status line so SSH banners and
    # embedded spaces/newlines cannot break the single-line parse below.
    f'err=$(tail -c 300 {shlex.quote(pcap_name + ".err")} 2>/dev/null'
    ' | base64 2>/dev/null | tr -d "\\n"); '
    "printf '%s %s %s\\n' \"$st\" \"$sz\" \"${err:--}\""
)

ssh_command = [
    'sudo', '-u', nfa_user,
    'ssh', '-o', 'StrictHostKeyChecking=no', '-o', 'ConnectTimeout=10', '-o', 'BatchMode=yes',
    '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',
    f'{ssh_user}@{device_ip}',
    remote_status
]

try:
    result = subprocess.run(
        ssh_command, capture_output=True, text=True, errors='replace', timeout=15
    )
except subprocess.TimeoutExpired:
    fail('SSH status poll timed out')
except Exception as exc:
    fail(str(exc))

if result.returncode != 0:
    error = (result.stderr or result.stdout or
             f'SSH exited with status {result.returncode}').strip()
    fail(error[:200], exit_code=result.returncode)

lines = [ln.rstrip('\r') for ln in result.stdout.splitlines() if ln.strip()]
parsed = lines[-1].split() if lines else []
if len(parsed) not in (2, 3) or parsed[0] not in ('RUNNING', 'DONE'):
    fail('Could not parse capture status')
running = parsed[0] == 'RUNNING'
try:
    size = int(parsed[1])
except ValueError:
    size = 0

error_output = ''
if len(parsed) == 3 and parsed[2] != '-':
    import base64
    try:
        error_output = base64.b64decode(parsed[2]).decode('utf-8', 'replace').strip()
    except Exception:
        error_output = ''

response = {
    'success': True,
    'device': device,
    'pcap_file': pcap_file,
    'running': running,
    'finished': not running,
    'size': size
}
# Only surface tcpdump's stderr when the capture produced no data; a normal
# run also writes "listening on ..." there and that would just be noise.
if not running and size == 0 and error_output:
    response['error_output'] = error_output
print(json.dumps(response))

PYTHON_PCAP_STATUS
        exit 0
        ;;
    run-device-command)
        # Run a safe command on a device
        read_post_body
        export POST_DATA
        
        python3 << 'PYTHON_END'
import json
import subprocess
import re
import os
import fcntl
import shlex
import hashlib
import stat
from pathlib import PurePosixPath

# Parse input
post_data = os.environ.get('POST_DATA', '{}')
try:
    params = json.loads(post_data)
except:
    params = {}

device = params.get('device', '')
command = params.get('command', '')
policy = params.get('policy', '')

if not isinstance(device, str) or not isinstance(command, str):
    print(json.dumps({'success': False, 'error': 'Device and command must be text'}))
    exit()

device = device.strip()
command = command.strip()

if not device or not command:
    print(json.dumps({'success': False, 'error': 'Missing device or command'}))
    exit()

if any(ord(ch) < 32 for ch in command):
    print(json.dumps({'success': False, 'error': 'Command contains control characters'}))
    exit()

if policy not in ('', 'ai-readonly'):
    print(json.dumps({'success': False, 'error': 'Unknown command policy'}))
    exit()

# Model-generated commands have a narrower, fail-closed policy than the
# interactive Device Details command runner. Keep this boundary independent so
# tightening Ask-AI cannot break existing manual diagnostic workflows.
if policy == 'ai-readonly':
    import sys
    policy_dir = os.path.dirname(os.environ.get('SCRIPT_FILENAME', ''))
    if not policy_dir:
        policy_dir = os.environ.get('WEB_ROOT', '/var/www/html')
    if policy_dir not in sys.path:
        sys.path.insert(0, policy_dir)
    try:
        from ai_command_policy import as_root, leave_modules_alone, validate_ai_readonly_command
        command_allowed, policy_error = validate_ai_readonly_command(command)
    except Exception:
        command_allowed, policy_error = False, 'Ask-AI command policy is unavailable'
    if not command_allowed:
        print(json.dumps({'success': False, 'error': policy_error}))
        exit()

FORBIDDEN_PATTERNS = [
    r'\bmlxlink\b',
    r'\bonie-install\b',
    # "nv show system reboot ..." (reason, history) only reads; the word is
    # refused everywhere else.
    r'(?<!\bnv show system )\breboot\b',
    r'\bshutdown\b',
    # Block write-side nv config subcommands (apply/replace/save/delete/patch)
    r'\bnv\s+config\s+(apply|replace|save|delete|patch|edit|detach|history)\b',
    r'\bnv\s+set\b',
    r'\bnv\s+unset\b',
    r'\bztp\b',
]
for pattern in FORBIDDEN_PATTERNS:
    if re.search(pattern, command, re.IGNORECASE):
        print(json.dumps({'success': False, 'error': 'Command is not allowed from Device Details'}))
        exit()

# Security: Whitelist of allowed command patterns (checked first)
ALLOWED_PATTERNS = [
    # NVUE commands (including abbreviations: nv sh, nv sho, nv show)
    r'^nv show\b',
    r'^nv sho\b',
    r'^nv sh\b',
    r'^sudo nv show\b',
    # NVUE config (read-only show/find/diff)
    r'^nv config show\b',
    r'^nv config diff\b',
    r'^nv config find\b',
    r'^sudo nv config show\b',
    r'^sudo nv config diff\b',
    r'^sudo nv config find\b',
    # FRR/vtysh commands
    r'^sudo vtysh -c ["\']show\b',
    r'^vtysh -c ["\']show\b',
    # Layer 1 diagnostics
    r'^sudo l1-show [A-Za-z0-9_.:-]+$',
    r'^l1-show [A-Za-z0-9_.:-]+$',
    # ethtool variants
    r'^(sudo )?(/sbin/)?ethtool( (-(m|S|i)|--show-fec))? [A-Za-z0-9_.:-]+$',
    # IP/network commands
    r'^(?:sudo )?ip (?:(?:-4|-6|-br|--brief|-d) )*(?:link|addr|route|neigh)\b',
    r'^/sbin/bridge fdb\b',
    r'^/sbin/bridge vlan\b',
    r'^bridge fdb\b',
    r'^bridge vlan\b',
    r'^sudo (/sbin/)?bridge fdb\b',
    r'^sudo (/sbin/)?bridge vlan\b',
    r'^lldpctl\b',
    r'^sudo lldpctl\b',
    # Bonding/LAG / MLAG (read-only status only)
    r'^cat /proc/net/bonding/[A-Za-z0-9_.:-]+$',
    r'^sudo cat /proc/net/bonding/[A-Za-z0-9_.:-]+$',
    # Interface MTU from sysfs (read-only, one fixed attribute per interface)
    r'^cat /sys/class/net/[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}/mtu$',
    r'^sudo cat /sys/class/net/[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}/mtu$',
    r'^clagctl$',
    r'^sudo clagctl$',
    r'^clagctl status$',
    r'^sudo clagctl status$',
    # NFA on-switch colored interface view (read-only)
    r'^nvt$',
    r'^/usr/local/bin/nvt$',
    # Hardware/sensors
    r'^sensors\b',
    r'^sudo sensors\b',
    r'^smonctl\b',
    r'^sudo smonctl\b',
    r'^decode-syseeprom\b',
    r'^sudo decode-syseeprom\b',
    r'^cl-resource-query\b',
    r'^sudo cl-resource-query\b',
    # Logs
    r'^cat /var/log/[A-Za-z0-9_.@:/+-]+$',
    r'^cat /tmp/live_[A-Za-z0-9_.:-]+$',
    r'^cat /tmp/tail_[A-Za-z0-9_.:-]+$',
    r'^cat /tmp/clsupport\.log$',
    r'^sudo cat /var/log/[A-Za-z0-9_.@:/+-]+$',
    r'^tail\b',
    r'^sudo tail\b',
    r'^journalctl\b',
    r'^sudo journalctl\b',
    r'^dmesg\b',
    r'^sudo dmesg\b',
    # System
    r'^uptime$',
    r'^sudo uptime$',
    r'^free\b',
    r'^sudo free\b',
    r'^df\b',
    r'^sudo df\b',
    r'^ls -t /var/support/cl_support\*\.txz$',
    r'^pgrep\b',
    # Process cleanup is limited to a quoted NFA-owned temp path. A later
    # device-bound validator ensures the path belongs to the selected device.
    r'^sudo pkill -f "/tmp/(?:capture_[A-Za-z0-9_.:-]+\.pcap|(?:live|tail)_[A-Za-z0-9_.:-]+)"$',
    r'^find /tmp -name "(?:capture_\*\.pcap|live_\*\.txt|tail_\*\.txt)"(?: -mmin \+[0-9]+ -delete)?$',
    # Packet capture
    r'^sudo timeout ([1-9]|[1-9][0-9]|[12][0-9]{2}|300) tcpdump -U -i [A-Za-z0-9_.:-]+ -nnnn -w /tmp/capture_[A-Za-z0-9_.:-]+\.pcap( -c [1-9][0-9]{0,5})?( [A-Za-z0-9_.:/ -]+)?$',
    # ifdown/ifup are not here on purpose. The migration port bounce runs
    # its own bounded script (nfa/migration_bounce.py); from this runner
    # "sudo /usr/sbin/ifdown -a" was accepted for every selected switch.
    # Diagnostic bundle
    # Delete cl-support files only
    r'^sudo rm -f "/var/support/cl_support[A-Za-z0-9_.:-]+\.(?:txz|tar\.xz|tar\.gz)"$',
    r'^sudo rm -f /var/support/cl_support\*\.txz$',
    # Delete PCAP capture files
    r'^sudo rm -f "/tmp/capture_[A-Za-z0-9_.:-]+\.pcap"$',
    r'^sudo rm -f /tmp/capture_\*\.pcap$',
    r'^sudo rm -f "/tmp/live_[A-Za-z0-9_.:-]+\.txt"$',
    r'^sudo rm -f "/tmp/tail_[A-Za-z0-9_.:-]+\.txt"$',
]

# A single stderr-to-/dev/null suffix is used by the existing status polling
# commands.  Preserve that exact form, but reject every other redirection.
validation_command = command
if validation_command.endswith(' 2>/dev/null'):
    validation_command = validation_command[:-len(' 2>/dev/null')].rstrip()

def has_expandable_dollar(text):
    """A `$` the device's shell would expand: any outside single quotes.

    The command reaches the device as one ssh argument, so its shell parses
    it once and expands nothing inside single quotes. That is where a filter
    needs it: awk '{print $1}', grep 'Established$'.
    """
    quote = None
    for char in text:
        if char in ('"', "'"):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
            continue
        if char == '$' and quote != "'":
            return True
    return False


# Reject shell operators before considering command prefixes.  Pipes are
# parsed separately below and only safe filter commands may appear on the RHS.
if (re.search(r'[;&`<>\\\r\n]', validation_command)
        or has_expandable_dollar(validation_command)):
    print(json.dumps({'success': False, 'error': 'Command contains unsafe characters'}))
    exit()


def split_unquoted_pipes(text):
    """Split shell pipelines without treating quoted pattern pipes as syntax."""
    segments = []
    quote = None
    start = 0
    for index, char in enumerate(text):
        if char in ('"', "'"):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
            continue
        if char == '|' and quote is None:
            if ((index > 0 and text[index - 1] == '|') or
                    (index + 1 < len(text) and text[index + 1] == '|')):
                raise ValueError('Shell logical operators are not allowed')
            segment = text[start:index].strip()
            if not segment:
                raise ValueError('Pipeline contains an empty command')
            segments.append(segment)
            start = index + 1
    if quote is not None:
        raise ValueError('Command contains an unmatched quote')
    final = text[start:].strip()
    if not final:
        raise ValueError('Pipeline contains an empty command')
    segments.append(final)
    return segments


def has_unquoted_expansion(text):
    """Detect glob/brace/tilde expansion that could create file operands."""
    quote = None
    for char in text:
        if char in ('"', "'"):
            if quote is None:
                quote = char
            elif quote == char:
                quote = None
            continue
        if quote is None and char in '*?[]{}~':
            return True
    return False


try:
    pipeline = split_unquoted_pipes(validation_command)
    pipeline_tokens = [shlex.split(segment, posix=True) for segment in pipeline]
except ValueError as exc:
    print(json.dumps({'success': False, 'error': str(exc)}))
    exit()

if any(not tokens for tokens in pipeline_tokens):
    print(json.dumps({'success': False, 'error': 'Pipeline contains an empty command'}))
    exit()

if any(has_unquoted_expansion(segment) for segment in pipeline[1:]):
    print(json.dumps({
        'success': False,
        'error': 'Pipeline filters cannot use shell pathname expansion',
    }))
    exit()

base_command = pipeline[0]

# Check the source command against the whitelist.  Matching only the first
# pipeline segment prevents a safe prefix from authorizing an arbitrary RHS.
command_allowed = False
for pattern in ALLOWED_PATTERNS:
    if re.match(pattern, base_command, re.IGNORECASE):
        command_allowed = True
        break

# If not in whitelist, reject
if not command_allowed:
    print(json.dumps({'success': False, 'error': 'Command not in whitelist. Allowed: nv show, nv config show/diff/find, sudo vtysh -c "show...", ip link/addr/route/neigh, bridge fdb/vlan, lldpctl, ethtool, l1-show, clagctl, journalctl, dmesg, cat /var/log/..., tail, uptime, free, df'}))
    exit()


def has_parent_traversal(token):
    return '/' in token and '..' in PurePosixPath(token).parts


if any(
    has_parent_traversal(token)
    for tokens in pipeline_tokens
    for token in tokens
):
    print(json.dumps({'success': False, 'error': 'Command path traversal is not allowed'}))
    exit()


def approved_read_path(path):
    if has_parent_traversal(path):
        return False
    return bool(
        re.fullmatch(r'/proc/net/bonding/[A-Za-z0-9_.:-]+', path)
        or re.fullmatch(r'/var/log/[A-Za-z0-9_.@:/+-]+', path)
        or re.fullmatch(r'/tmp/(?:live|tail)_[A-Za-z0-9_.:-]+', path)
        or path == '/tmp/clsupport.log'     # why a cl-support made no bundle
        or re.fullmatch(r'/sys/class/net/[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}/mtu', path)
    )


def strip_sudo(tokens):
    return tokens[1:] if tokens and tokens[0] == 'sudo' else tokens


def safe_device_component(value):
    component = re.sub(r'[^A-Za-z0-9-]', '_', value)
    if len(component) > 80:
        digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]
        component = f'{component[:64]}_{digest}'
    return component


def lock_device_key(value):
    component = re.sub(r'[^A-Za-z0-9-]', '_', value)
    digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]
    return f'{component[:48]}_{digest}'


_using_secure_lock_dir = bool(os.environ.get('FABRIC_LOCK_DIR'))


def open_owned_lock(path):
    if not hasattr(os, 'O_NOFOLLOW'):
        raise RuntimeError('Secure lock files are not supported on this host')
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    if hasattr(os, 'O_CLOEXEC'):
        flags |= os.O_CLOEXEC
    # Locks in the private secure dir must be group-shared (0660): the CGI
    # (www-data) and CLI/admin users serialize on the same per-device file.
    mode = 0o660 if _using_secure_lock_dir else 0o600
    descriptor = os.open(path, flags, mode)
    metadata = os.fstat(descriptor)
    # In the private secure lock dir (FABRIC_LOCK_DIR, chmod 700/770) directory
    # permissions prevent squatting; O_NOFOLLOW blocks symlinks — uid check is
    # redundant and breaks cross-user sharing (www-data CGI vs the user's shell).
    if not stat.S_ISREG(metadata.st_mode) or (not _using_secure_lock_dir and metadata.st_uid != os.geteuid()):
        os.close(descriptor)
        raise PermissionError('Unsafe command lock file')
    # Only the owner may fchmod; a non-owner sharing the lock must not fail.
    if metadata.st_uid == os.geteuid():
        os.fchmod(descriptor, mode)
    return os.fdopen(descriptor, 'w')


def classify_scoped_cleanup(tokens):
    """Return the lock-bypass cleanup kind for this device, or None."""
    if len(tokens) != 4 or tokens[0] != 'sudo':
        return None
    # Browser-created PCAP names use the full sanitized hostname. Dedicated
    # live/tail builders cap long names and add a hash to stay below NAME_MAX.
    capture_device = re.sub(r'[^A-Za-z0-9-]', '_', device)
    runtime_device = safe_device_component(device)
    capture_prefix = f'/tmp/capture_{capture_device}_'
    live_prefix = f'/tmp/live_{runtime_device}_'
    tail_prefix = f'/tmp/tail_{runtime_device}_'

    if tokens[1:3] == ['pkill', '-f']:
        pattern = tokens[3]
        if '..' in pattern:
            return None
        if pattern in {live_prefix, tail_prefix}:
            return 'kill'
        if (
            pattern.startswith(capture_prefix)
            and re.fullmatch(r'/tmp/capture_[A-Za-z0-9_.:-]+\.pcap', pattern)
        ):
            return 'kill'
        if (
            pattern.startswith((live_prefix, tail_prefix))
            and re.fullmatch(r'/tmp/(?:live|tail)_[A-Za-z0-9_.:-]+\.txt', pattern)
        ):
            return 'kill'
        return None

    if tokens[1:3] == ['rm', '-f']:
        path = tokens[3]
        if '..' in path:
            return None
        if (
            path.startswith(capture_prefix)
            and re.fullmatch(r'/tmp/capture_[A-Za-z0-9_.:-]+\.pcap', path)
        ):
            return 'remove'
        if (
            path.startswith((live_prefix, tail_prefix))
            and re.fullmatch(r'/tmp/(?:live|tail)_[A-Za-z0-9_.:-]+\.txt', path)
        ):
            return 'remove'
    return None


def validate_ip_command(tokens):
    if len(tokens) < 2 or tokens[0] != 'ip':
        return False
    index = 1
    # Address-family, brief and details flags may precede the read-only subcommand.
    while index < len(tokens) and tokens[index] in {'-4', '-6', '-br', '--brief', '-d'}:
        index += 1
    if len(tokens) <= index:
        return False
    family = tokens[index]
    allowed_actions = {
        'link': {'show', 'list'},
        'addr': {'show', 'list'},
        'route': {'show', 'list', 'get'},
        'neigh': {'show', 'list', 'get'},
    }
    if family not in allowed_actions:
        return False
    return len(tokens) == index + 1 or tokens[index + 1] in allowed_actions[family]


def validate_bridge_command(tokens):
    if not tokens or tokens[0] not in {'bridge', '/sbin/bridge'}:
        return False
    if len(tokens) < 2 or tokens[1] not in {'fdb', 'vlan'}:
        return False
    return len(tokens) == 2 or tokens[2] in {'show', 'list'}


def validate_vtysh_command(tokens):
    bare = strip_sudo(tokens)
    if len(bare) != 3 or bare[:2] != ['vtysh', '-c']:
        return False
    inner = bare[2].strip()
    if not re.match(r'^show(?:\s|$)', inner, re.IGNORECASE):
        return False
    if re.search(r'[<>;&`$\\\r\n]', inner):
        return False
    if '|' not in inner:
        return True
    # FRR output modifiers are interpreted by vtysh itself inside the quoted
    # -c string, never by the shell. Permit exactly one safe filter tail; '^'
    # anchors a filter regex ("| include ^neighbor").
    _head, _sep, tail = inner.partition('|')
    return bool(
        '|' not in tail
        and re.fullmatch(
            r'\s*(?:include|exclude|begin|section)\s+[A-Za-z0-9_.:/,@%+=^ -]{1,160}',
            tail,
            re.IGNORECASE,
        )
    )


def validate_journalctl_command(tokens):
    bare = strip_sudo(tokens)
    if not bare or bare[0] != 'journalctl':
        return False
    # Follow mode (-f/--follow) never terminates and is intentionally absent:
    # this endpoint runs synchronously and would only hit the 30s timeout.
    # The async Live Log Tail feature covers follow mode.
    flags = {
        '-k', '--dmesg', '--no-pager', '--utc', '--reverse', '--quiet',
        '--merge', '-b', '--boot', '-x', '--catalog', '--all',
        '-e', '--pager-end', '--no-full', '--full',
        '--no-hostname', '--no-tail', '--show-cursor', '--disk-usage',
        '--list-boots', '--list-fields', '--header', '--facility',
    }
    value_options = {
        '-n', '--lines', '-u', '--unit', '-p', '--priority', '-o',
        '--output', '-S', '--since', '-U', '--until', '-g', '--grep',
        '-t', '--identifier', '--cursor', '--after-cursor',
        '--namespace', '--output-fields',
    }
    # Namespace selection does not read a path and remains a read-only source
    # selector. File/directory/root/image/cursor-file and every maintenance
    # option are intentionally absent.
    index = 1
    while index < len(bare):
        token = bare[index]
        if token in flags or re.fullmatch(r'-[kxarqe]+', token):
            index += 1
            continue
        if token in value_options:
            index += 1
            if index >= len(bare) or not bare[index] or len(bare[index]) > 512:
                return False
            # Its number can be left out: journalctl obeys "-n --vacuum-size=1K", which deletes the logs
            if token in ('-n', '--lines') and not re.fullmatch(r'\+?[0-9]+|all', bare[index]):
                return False
            index += 1
            continue
        if any(
            token.startswith(option + '=')
            for option in value_options if option.startswith('--')
        ):
            _option, value = token.split('=', 1)
            if not value or len(value) > 512:
                return False
            index += 1
            continue
        if re.fullmatch(r'-(?:n|u|p|o|S|U|g|t).{1,256}', token):
            index += 1
            continue
        if re.fullmatch(
            r'[A-Z][A-Z0-9_]{1,63}=[A-Za-z0-9_.:@%+/-]{1,256}', token
        ):
            index += 1
            continue
        return False
    return True


def validate_dmesg_command(tokens):
    bare = strip_sudo(tokens)
    if not bare or bare[0] != 'dmesg':
        return False
    # Follow mode (-w/-W) never terminates and is intentionally absent: this
    # endpoint runs synchronously; the Live Log Tail feature covers follow.
    safe_flags = {
        '-T', '--ctime', '--reltime', '--notime', '-x', '--decode',
        '--nopager', '-H', '--human',
        '-k', '--kernel', '-u', '--userspace', '-P',
        '--nopager', '-L', '--color', '-J', '--json',
    }
    for token in bare[1:]:
        if token in safe_flags:
            continue
        if token.startswith(('--level=', '--facility=', '--color=', '--time-format=')):
            continue
        return False
    return True


def uses_follow_mode(tokens):
    """Detect journalctl/dmesg follow/streaming flags so the synchronous
    runner can point the user at Live Log Tail instead of a generic error."""
    bare = strip_sudo(tokens)
    if not bare:
        return False
    if bare[0] == 'journalctl':
        return any(
            token in ('-f', '--follow')
            or re.fullmatch(r'-[kxarqe]*f[kxarqfe]*', token)
            for token in bare[1:]
        )
    if bare[0] == 'dmesg':
        return any(
            token in ('-w', '-W', '--follow', '--follow-new')
            for token in bare[1:]
        )
    if bare[0] == 'tail':
        return any(re.match(r'-[0-9qvz]*[fF]|--follow|--retry', token) for token in bare[1:])
    return False


def validate_lldpctl_command(tokens):
    bare = strip_sudo(tokens)
    if not bare or bare[0] != 'lldpctl':
        return False
    rest = bare[1:]
    if rest[:1] == ['-f']:
        if len(rest) < 2 or rest[1] not in {'plain', 'keyvalue', 'json', 'xml', 'json0'}:
            return False
        rest = rest[2:]
    return len(rest) <= 1 and (
        not rest or re.fullmatch(r'[A-Za-z0-9_.:-]{1,64}', rest[0]) is not None
    )


def validate_tcpdump_command(tokens):
    if len(tokens) < 10 or tokens[:2] != ['sudo', 'timeout']:
        return False
    try:
        duration = int(tokens[2])
    except (TypeError, ValueError):
        return False
    if not 1 <= duration <= 300 or tokens[3:6] != ['tcpdump', '-U', '-i']:
        return False
    if re.fullmatch(r'[A-Za-z0-9_.:-]{1,64}', tokens[6]) is None:
        return False
    if tokens[7:9] != ['-nnnn', '-w']:
        return False
    if re.fullmatch(r'/tmp/capture_[A-Za-z0-9_.:-]+\.pcap', tokens[9]) is None:
        return False
    index = 10
    if index < len(tokens) and tokens[index] == '-c':
        index += 1
        if index >= len(tokens) or re.fullmatch(r'[1-9][0-9]{0,5}', tokens[index]) is None:
            return False
        index += 1
    # The remaining argv is a deliberately small BPF-token subset. No token
    # may begin with '-' so tcpdump options such as -w/-F/-r/-C/-z/-Z cannot
    # be smuggled through the user-facing filter field.
    for token in tokens[index:]:
        if token.startswith('-') or re.fullmatch(r'[A-Za-z0-9_.:/-]+', token) is None:
            return False
    return True


def validate_base_argv(tokens):
    bare = strip_sudo(tokens)
    if not bare:
        return False
    executable = bare[0]
    if executable == 'killall':
        return False
    if executable == 'pkill':
        return classify_scoped_cleanup(tokens) == 'kill'
    if executable == 'rm' and len(bare) == 3 and bare[:2] == ['rm', '-f']:
        path = bare[2]
        if path == '/tmp/capture_*.pcap':
            return True
        if path.startswith(('/tmp/capture_', '/tmp/live_', '/tmp/tail_')):
            return classify_scoped_cleanup(tokens) == 'remove'
    # Read-only ip/bridge show commands are accepted with or without sudo,
    # matching the Ask-AI read-only policy.
    if executable == 'ip':
        return validate_ip_command(bare)
    if executable in {'bridge', '/sbin/bridge'}:
        return validate_bridge_command(bare)
    if executable == 'vtysh':
        return validate_vtysh_command(tokens)
    if executable == 'journalctl':
        return validate_journalctl_command(tokens)
    if executable == 'dmesg':
        return validate_dmesg_command(tokens)
    if executable == 'sensors':
        return bare == ['sensors']
    if executable in {'smonctl', 'decode-syseeprom', 'cl-resource-query'}:
        return len(bare) == 1
    if executable == 'lldpctl':
        return validate_lldpctl_command(tokens)
    if executable == 'clagctl':
        return bare in (['clagctl'], ['clagctl', 'status'])
    if executable == 'timeout' and len(bare) >= 3 and bare[2] == 'tcpdump':
        return validate_tcpdump_command(tokens)
    return True


def validate_base_paths(tokens):
    offset = 1 if tokens and tokens[0] == 'sudo' else 0
    if len(tokens) <= offset:
        return False
    executable = tokens[offset]
    args = tokens[offset + 1:]
    if executable == 'cat':
        return len(args) == 1 and approved_read_path(args[0])
    if executable == 'tail':
        paths = []
        index = 0
        value_options = {'-n', '--lines', '-c', '--bytes'}
        flag_options = {'-q', '--quiet', '--silent', '-v', '--verbose', '-z', '--zero-terminated'}
        while index < len(args):
            arg = args[index]
            if arg in value_options:
                index += 1
                if index >= len(args) or not re.fullmatch(r'[+-]?[0-9]+', args[index]):
                    return False
            elif arg in flag_options or re.fullmatch(r'-(?:[nc])?[+-]?[0-9]+', arg):
                pass
            elif arg.startswith('-'):
                return False
            else:
                paths.append(arg)
            index += 1
        return all(approved_read_path(path) for path in paths)
    return True


if uses_follow_mode(pipeline_tokens[0]):
    print(json.dumps({
        'success': False,
        'error': 'Follow/streaming flags never exit and would only time out here; use the Live Log Tail feature instead',
    }))
    exit()

if not validate_base_paths(pipeline_tokens[0]):
    print(json.dumps({'success': False, 'error': 'Command may only read approved diagnostic paths'}))
    exit()

if not validate_base_argv(pipeline_tokens[0]):
    print(json.dumps({'success': False, 'error': 'Command arguments are not allowed'}))
    exit()

scoped_cleanup_kind = (
    classify_scoped_cleanup(pipeline_tokens[0])
    if len(pipeline_tokens) == 1 else None
)


def validate_grep(args):
    value_options = {
        '-A', '-B', '-C', '-m', '--after-context', '--before-context',
        '--context', '--max-count', '-e', '--regexp',
    }
    safe_flags = re.compile(r'-(?:[ivncHhsoqwxEFG]+|[ABCm][0-9]+)$')
    positionals = []
    explicit_pattern = False
    index = 0
    while index < len(args):
        arg = args[index]
        # A "/" does not make an argument a file: the only operand accepted
        # below is the pattern itself (grep 10.0.0.0/24), so grep reads stdin.
        if arg in {'-f', '--file', '-r', '-R', '--recursive'}:
            return False
        if arg in value_options:
            index += 1
            if index >= len(args):
                return False
            value = args[index]
            if arg in {'-e', '--regexp'}:
                explicit_pattern = True
            elif not re.fullmatch(r'[0-9]+', value):
                return False
        elif arg.startswith('--'):
            if not re.fullmatch(
                r'--(?:color(?:=(?:never|always|auto))?|line-buffered|'
                r'binary-files=(?:binary|text|without-match)|word-regexp|'
                r'line-regexp|ignore-case|invert-match|line-number|quiet|count)', arg
            ):
                return False
        elif arg.startswith('-'):
            if not safe_flags.fullmatch(arg):
                return False
        else:
            positionals.append(arg)
        index += 1
    return len(positionals) == (0 if explicit_pattern else 1)


def validate_line_selector(name, args):
    if name in {'head', 'tail'}:
        value_options = {'-n', '--lines', '-c', '--bytes'}
        flags = {'-q', '--quiet', '--silent', '-v', '--verbose', '-z', '--zero-terminated'}
    else:
        value_options = set()
        flags = set()
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in value_options:
            index += 1
            if index >= len(args) or not re.fullmatch(r'[+-]?[0-9]+', args[index]):
                return False
        elif arg in flags or re.fullmatch(r'-(?:[nc])?[+-]?[0-9]+', arg):
            pass
        else:
            return False
        index += 1
    return True


def validate_filter(tokens):
    name = tokens[0]
    args = tokens[1:]
    if '/' in name or name not in {
        'grep', 'head', 'tail', 'wc', 'sort', 'uniq', 'cut', 'awk', 'sed'
    }:
        return False
    if name == 'grep':
        return validate_grep(args)
    if name in {'head', 'tail'}:
        return validate_line_selector(name, args)
    if name == 'wc':
        return all(re.fullmatch(r'-[clmwL]+', arg) for arg in args)
    if name == 'sort':
        # Sorting stdin is safe; file operands and output-file options are not.
        return all(
            re.fullmatch(r'-(?:[bdfgiMhnRrSsuVz]+|k[0-9.,]+|t.)', arg)
            or re.fullmatch(r'--(?:numeric-sort|reverse|unique|stable|ignore-case)', arg)
            for arg in args
        )
    if name == 'uniq':
        return all(
            re.fullmatch(r'-(?:[cdiu]+|[fsw][0-9]+)', arg)
            for arg in args
        )
    if name == 'cut':
        return bool(args) and all(
            re.fullmatch(r'-(?:[bcf][0-9,.-]+|d.)', arg)
            or arg in {'-s', '--only-delimited', '--complement'}
            for arg in args
        )
    if name == 'awk':
        if len(args) != 1:
            return False
        program = args[0]
        # One argument must be the program itself: "-f/etc/passwd" is one
        # argument too, and names a program file.
        if program.startswith('-'):
            return False
        # ARGV/ARGC name input files from inside the program
        # (BEGIN{ARGV[1]="/etc/..."; ARGC=2}); ENVIRON reads the environment.
        # gawk reaches the same through SYMTAB["AR" "GV"], and calls any
        # function, system() included, by name with @f(): no "@" at all.
        return not re.search(
            r'\b(?:system|getline|close)\s*\(|\bgetline\b|@|\|'
            r'|\b(?:ARGV|ARGC|ENVIRON|SYMTAB|FUNCTAB|PROCINFO)\b',
            program,
            re.IGNORECASE,
        )
    if name == 'sed':
        scripts = []
        index = 0
        while index < len(args):
            if args[index] in {'-n', '-E', '-r'}:
                index += 1
                continue
            if args[index] in {'-e', '--expression'}:
                index += 1
                if index >= len(args):
                    return False
                scripts.append(args[index])
            elif args[index].startswith('-'):
                return False
            elif scripts:
                return False
            else:
                scripts.append(args[index])
            index += 1
        if not scripts:
            return False
        for script in scripts:
            if len(script) >= 4 and script[0] == 's':
                delimiter = script[1]
                if delimiter.isalnum() or delimiter.isspace():
                    return False
                parts = script.split(delimiter)
                if len(parts) != 4 or not re.fullmatch(r'[gIp0-9]*', parts[3]):
                    return False
            elif not re.fullmatch(
                r'(?:(?:[0-9]+|\$)(?:,(?:[0-9]+|\$))?|/[^/]+/)[pd]', script
            ):
                return False
        return True
    return False


if len(pipeline_tokens) > 1:
    # Cleanup/capture commands have side effects and are never valid pipeline
    # sources, even though they are retained for existing UI workflows.
    if re.match(r'^(?:sudo (?:rm|killall|pkill|timeout)|find\b)', base_command):
        print(json.dumps({'success': False, 'error': 'This command cannot be piped'}))
        exit()
    if not all(validate_filter(tokens) for tokens in pipeline_tokens[1:]):
        print(json.dumps({
            'success': False,
            'error': 'Behind a pipe only grep, head, tail, wc, sort, uniq, cut, awk and sed are allowed, without files and with their usual options',
        }))
        exit()

# Validate device name (must be a valid hostname pattern)
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    print(json.dumps({'success': False, 'error': 'Invalid device name format'}))
    exit()

# Read config from nfa.conf
def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

nfa_conf = read_nfa_conf()
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))

# Get device management IP and username
# Priority: devices.yaml (always available) -> Ansible inventory (optional)
device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found in inventory or devices.yaml'}))
    exit()

# ssh -tt delivers a pty, so every line arrives CRLF-terminated. Strip the
# trailing '\r' per line so JS line parsers (cl-support ls paths, VRF/port
# lists, single-value lookups) see clean values. Defined before the try so
# the TimeoutExpired handler can reuse it on partial output.
def strip_cr(text):
    if not text:
        return text
    return '\n'.join(line[:-1] if line.endswith('\r') else line
                     for line in text.split('\n'))

# journalctl/cat over many devices can push tens of MB; cap stdout so the
# JSON payload stays bounded and the browser does not freeze.
STDOUT_CAP = 512 * 1024

# Execute command via SSH using management IP
try:
    # Manual port mutations participate in the same lock as deploy/provision.
    # Keep diagnostics available while a detached deployment is running.
    if re.match(r'^sudo /usr/sbin/if(?:down|up) ', command):
        fabric_lock_path = os.environ.get('FABRIC_LOCK_FILE') or os.path.join(
            os.environ.get('FABRIC_LOCK_DIR') or '/tmp', 'fabric-api.lock')
        fabric_lock = open(fabric_lock_path, 'a+')
        try:
            fcntl.flock(fabric_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({'success': False, 'locked': True, 'error': 'Another config or device operation is running'}))
            exit()
    # Private service-owned lock dir (exported by the shell wrapper) instead
    # of world-writable /tmp, so other local users cannot pre-create the
    # predictable path and wedge this device via the uid check below.
    _lock_dir = os.environ.get('FABRIC_LOCK_DIR') or '/tmp'
    lock_path = f"{_lock_dir}/nfa-run-device-command-{lock_device_key(device)}.lock"
    lock_fd = None
    # A long tcpdump owns the normal per-device command lock. Only a command
    # already proven to target this device's NFA temp path may bypass it, so
    # Stop can interrupt that process. Every other command keeps serialization.
    if scoped_cleanup_kind is None:
        lock_fd = open_owned_lock(lock_path)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({'success': False, 'error_code': 'device_busy', 'error': 'Another command is already running on this device'}))
            exit()

    # Determine timeout based on command - longer for tcpdump, cl-support
    cmd_timeout = 30
    if 'tcpdump' in command or 'cl-support' in command:
        # Extract timeout value from command if present
        timeout_match = re.search(r'timeout\s+(\d+)', command)
        if timeout_match:
            cmd_timeout = int(timeout_match.group(1)) + 10  # Add 10s buffer
        else:
            cmd_timeout = 120  # Default 2 minutes for long commands

    # The command runs under a pseudo-terminal, where journalctl and systemctl
    # open a pager and wait for a key until the timeout.
    if re.match(r'(?:sudo\s+)?(?:journalctl|systemctl)\b', command) and '--no-pager' not in command:
        command = re.sub(r'\b(journalctl|systemctl)\b', r'\1 --no-pager', command, count=1)
    execution_command = command
    if policy == 'ai-readonly':
        execution_command = leave_modules_alone(as_root(command), nfa_conf.get('READ_OPTICS_ON_5_11'))
    if scoped_cleanup_kind == 'kill':
        # Avoid pkill matching the short-lived remote shell that contains the
        # literal requested path. `[/]tmp/...` matches the worker marker but
        # not its own bracketed pattern text. Validation has already limited
        # the marker charset, so only filename dots need regex escaping.
        marker = pipeline_tokens[0][3]
        process_pattern = '[/]' + marker[1:].replace('.', '[.]')
        execution_command = (
            f'sudo pkill -f {shlex.quote(process_pattern)}'
        )
    
    # The deadline is enforced by timeout(1) running as the collector. The web
    # user cannot signal the root-owned sudo that holds ssh, so when only
    # subprocess enforced it the kill failed with EPERM and the request then
    # waited for a command that never ends (a pager, "free -s 1"), holding
    # one of the few fcgiwrap workers.
    ssh_command = [
        'sudo', '-u', nfa_user,
        'timeout', '-k', '5', str(cmd_timeout),
        'ssh', '-tt',  # Force pseudo-tty for unbuffered output
        '-o', 'StrictHostKeyChecking=no',
        '-o', 'ConnectTimeout=10',
        '-o', 'BatchMode=yes',
        '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',  # Suppress warnings
        f'{ssh_user}@{device_ip}',  # Use username@IP from devices.yaml/inventory
        execution_command
    ]

    import time
    started = time.monotonic()
    try:
        result = subprocess.run(
            ssh_command,
            capture_output=True,
            text=True, errors='replace',
            timeout=cmd_timeout + 20  # backstop only; timeout(1) ends it first
        )
    except PermissionError:
        # The backstop fired and the kill was refused (see the note above).
        print(json.dumps({
            'success': False,
            'error': f'Command timed out ({cmd_timeout}s)',
            'timed_out': True,
            'output': '',
        }))
        exit()
    
    stdout = strip_cr(result.stdout)
    stderr = strip_cr(result.stderr)

    if len(stdout) > STDOUT_CAP:
        stdout = stdout[:STDOUT_CAP] + '\n[output truncated at 512 KB]'

    # 124: timeout(1) ended the command. When it has to use KILL it signals
    # its own process group, itself included, so that case arrives as -9
    # (or 137 through a shell). A remote "timeout N tcpdump" also exits 124,
    # but well before this deadline.
    if (result.returncode in (124, 137, -9)
            and time.monotonic() - started >= cmd_timeout - 1):
        print(json.dumps({
            'success': False,
            'error': f'Command timed out ({cmd_timeout}s)',
            'timed_out': True,
            'output': stdout,
        }))
        exit()

    command_ok = result.returncode == 0
    # A last grep that finds nothing ends with 1, and that is an answer; with -c it is a 0
    if (result.returncode == 1 and stdout.strip() in ('', '0') and not stderr.strip()
            and len(pipeline_tokens) > 1 and pipeline_tokens[-1][0] == 'grep'):
        command_ok, stdout = True, stdout if stdout.strip() else '(no line matches)\n'
    response = {
        'success': command_ok,
        'device': device,
        'command': command,
        'output': stdout,
        'error_output': stderr,
        'exit_code': result.returncode
    }
    if not command_ok:
        response['error'] = (stderr or stdout or
                             f'Command exited with status {result.returncode}').strip()[:1000]
    print(json.dumps(response))

except subprocess.TimeoutExpired as exc:
    # Return whatever the command produced before the deadline instead of
    # discarding everything it printed during the timeout window.
    partial = exc.stdout or ''
    if isinstance(partial, bytes):
        partial = partial.decode('utf-8', 'replace')
    partial = strip_cr(partial)
    if len(partial) > STDOUT_CAP:
        partial = partial[:STDOUT_CAP] + '\n[output truncated at 512 KB]'
    print(json.dumps({
        'success': False,
        'error': f'Command timed out ({cmd_timeout}s)',
        'timed_out': True,
        'output': partial,
    }))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON_END
        ;;
    run-audit-pack)
        # Run one named read-only audit pack on a device in a single SSH
        # session. Only a server-side pack NAME is accepted; the compound
        # command is composed locally from ai_audit_packs.py, whose commands
        # are individually validated against the Ask-AI read-only policy at
        # module import, so the policy surface does not widen.
        read_post_body
        export POST_DATA

        python3 << 'PYTHON_END'
import json
import subprocess
import re
import os
import sys
import fcntl
import hashlib
import stat

# Parse input
post_data = os.environ.get('POST_DATA', '{}')
try:
    params = json.loads(post_data)
except:
    params = {}

device = params.get('device', '')
pack = params.get('pack', '')

if not isinstance(device, str) or not isinstance(pack, str):
    print(json.dumps({'success': False, 'error': 'Device and pack must be text'}))
    exit()

device = device.strip()
pack = pack.strip()

if not device or not pack:
    print(json.dumps({'success': False, 'error': 'Missing device or pack'}))
    exit()

# No raw shell is accepted here: the pack name only selects a server-side
# command list and the sentinel-wrapped compound is built below.
module_dir = os.path.dirname(os.environ.get('SCRIPT_FILENAME', ''))
if not module_dir:
    module_dir = os.environ.get('WEB_ROOT', '/var/www/html')
if module_dir not in sys.path:
    sys.path.insert(0, module_dir)
try:
    from ai_audit_packs import PACKS, build_compound
except Exception:
    print(json.dumps({'success': False, 'error': 'Audit pack module is unavailable'}))
    exit()

if pack not in PACKS:
    print(json.dumps({'success': False, 'error': 'Unknown audit pack'}))
    exit()

# Validate device name (must be a valid hostname pattern)
if (
    not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]{0,252}', device)
    or '..' in device
):
    print(json.dumps({'success': False, 'error': 'Invalid device name format'}))
    exit()


def lock_device_key(value):
    component = re.sub(r'[^A-Za-z0-9-]', '_', value)
    digest = hashlib.sha256(value.encode('utf-8')).hexdigest()[:16]
    return f'{component[:48]}_{digest}'


_using_secure_lock_dir = bool(os.environ.get('FABRIC_LOCK_DIR'))


def open_owned_lock(path):
    if not hasattr(os, 'O_NOFOLLOW'):
        raise RuntimeError('Secure lock files are not supported on this host')
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    if hasattr(os, 'O_CLOEXEC'):
        flags |= os.O_CLOEXEC
    mode = 0o660 if _using_secure_lock_dir else 0o600
    descriptor = os.open(path, flags, mode)
    metadata = os.fstat(descriptor)
    if not stat.S_ISREG(metadata.st_mode) or (not _using_secure_lock_dir and metadata.st_uid != os.geteuid()):
        os.close(descriptor)
        raise PermissionError('Unsafe command lock file')
    if metadata.st_uid == os.geteuid():
        os.fchmod(descriptor, mode)
    return os.fdopen(descriptor, 'w')


# Read config from nfa.conf (same method as run-device-command)
def read_nfa_conf():
    import re, shlex
    conf = {}
    conf_paths = ['/etc/nfa.conf', os.path.expanduser('~/nfa.conf')]
    for conf_path in conf_paths:
        if os.path.exists(conf_path):
            with open(conf_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        # Decode the same quoted values nfa-config emits.
                        # shlex performs no shell or variable expansion.
                        try:
                            val = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", val)     # a comment behind it
                            tokens = shlex.split(val.strip(), comments=False, posix=True)
                        except ValueError:
                            continue
                        conf[key.strip()] = tokens[0] if len(tokens) == 1 else val.strip()
            break
    return conf

nfa_conf = read_nfa_conf()
command = build_compound(pack, nfa_conf.get('READ_OPTICS_ON_5_11'))
ansible_dir = nfa_conf.get('ANSIBLE_DIR', os.path.expanduser('~/ansible'))
nfa_user = nfa_conf.get('NFA_USER', os.environ.get('USER', 'root'))

# Get device management IP and username
# Priority: devices.yaml (always available) -> Ansible inventory (optional)
device_ip = None
ssh_user = 'cumulus'
_devices_yaml_error = None
import sys
sys.path.insert(0, os.environ.get('NFA_DIR', ''))
try:
    from fabric_inventory import command_target
except ModuleNotFoundError:
    from nfa.fabric_inventory import command_target
try:
    device_ip, ssh_user = command_target(nfa_conf, ansible_dir, device)
except (OSError, ValueError) as exc:
    _devices_yaml_error = str(exc)


if not device_ip:
    if _devices_yaml_error:
        print(json.dumps({'success': False, 'error': _devices_yaml_error}))
    else:
        print(json.dumps({'success': False, 'error': f'Device {device} not found in inventory or devices.yaml'}))
    exit()

# Execute the compound command via SSH using management IP
try:
    # Private service-owned lock dir (exported by the shell wrapper) instead
    # of world-writable /tmp, so other local users cannot pre-create the
    # predictable path and wedge this device via the uid check below.
    _lock_dir = os.environ.get('FABRIC_LOCK_DIR') or '/tmp'
    lock_path = f"{_lock_dir}/nfa-run-device-command-{lock_device_key(device)}.lock"
    lock_fd = open_owned_lock(lock_path)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({'success': False, 'error_code': 'device_busy', 'error': 'Another command is already running on this device'}))
        exit()

    # A pack chains several short read-only commands in one session, so it
    # gets double the single-command budget while staying bounded.
    cmd_timeout = 60

    ssh_command = [
        'sudo', '-u', nfa_user,
        'ssh', '-tt',  # Force pseudo-tty for unbuffered output
        '-o', 'StrictHostKeyChecking=no',
        '-o', 'ConnectTimeout=10',
        '-o', 'BatchMode=yes',
        '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null',  # Suppress warnings
        f'{ssh_user}@{device_ip}',  # Use username@IP from devices.yaml/inventory
        command
    ]

    result = subprocess.run(
        ssh_command,
        capture_output=True,
        text=True, errors='replace',
        timeout=cmd_timeout
    )

    # ssh -tt delivers a pty, so lines arrive CRLF-terminated; strip the
    # trailing '\r' per line so downstream JS parsers see clean values.
    def strip_cr(text):
        if not text:
            return text
        return '\n'.join(line[:-1] if line.endswith('\r') else line
                         for line in text.split('\n'))

    stdout = strip_cr(result.stdout)
    stderr = strip_cr(result.stderr)

    STDOUT_CAP = 512 * 1024
    if len(stdout) > STDOUT_CAP:
        stdout = stdout[:STDOUT_CAP] + '\n[output truncated at 512 KB]'

    command_ok = result.returncode == 0
    response = {
        'success': command_ok,
        'device': device,
        'pack': pack,
        'command': command,
        'output': stdout,
        'error_output': stderr,
        'exit_code': result.returncode
    }
    if not command_ok:
        response['error'] = (stderr or stdout or
                             f'Command exited with status {result.returncode}').strip()[:1000]
    print(json.dumps(response))

except subprocess.TimeoutExpired:
    print(json.dumps({'success': False, 'error': f'Command timed out ({cmd_timeout}s)'}))
except Exception as e:
    print(json.dumps({'success': False, 'error': str(e)}))
PYTHON_END
        ;;
    "ansible-status")
        # Check if Ansible is configured and available
        if [[ -n "$ANSIBLE_DIR" ]] && [[ -d "$ANSIBLE_DIR" ]]; then
            # json.dumps keeps the response valid even if the path contains quotes/backslashes
            python3 - "$ANSIBLE_DIR" <<'PYTHON'
import json, sys
print(json.dumps({'success': True, 'configured': True, 'ansible_dir': sys.argv[1]}))
PYTHON
        else
            echo '{"success": true, "configured": false}'
        fi
        ;;
    "save-display-aliases")
        # Save DISPLAY aliases (real name -> P2P/field label) for both interfaces
        # (e.g. enP22p3s0f0np0 -> M1) and devices (e.g. tan-spine-01 -> SPINE-01).
        # Display-only (consumed by lldp.html); does not touch validation data.
        # Admin only (default auth gate at top of file). Generic: no naming hardcoded.
        ALIAS_MAX_BODY=1048576
        if [[ "${CONTENT_LENGTH:-}" =~ ^[0-9]+$ ]] && \
           (( CONTENT_LENGTH > ALIAS_MAX_BODY )); then
            echo '{"success": false, "error": "Aliases payload is too large"}'
            exit 0
        fi
        if [[ "${CONTENT_LENGTH:-}" =~ ^[0-9]+$ ]] && (( CONTENT_LENGTH > 0 )); then
            POST_DATA=$(dd bs=4096 count=$(( (CONTENT_LENGTH + 4095) / 4096 )) \
                iflag=fullblock 2>/dev/null | head -c "$CONTENT_LENGTH")
        else
            POST_DATA=$(cat)
        fi
        if [[ -x /usr/local/bin/nfa-config ]]; then
            eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
        fi
        WEB_ROOT="${WEB_ROOT:-/var/www/html}"
        NFA_DIR="${NFA_DIR:-/home/nfa/nfa}"
        NFA_USER="${NFA_USER:-nfa}"
        PROVISION_STATE_DIR="${NFA_PROVISION_STATE_DIR:-/var/lib/nfa/provision-state}"
        DIRECT_WRITE_STATE_DIR="${NFA_DIRECT_WRITE_STATE_DIR:-$PROVISION_STATE_DIR/config-write-journals}"
        ALIAS_FILE="$WEB_ROOT/display-aliases.json"
        SETUP_SAFETY="$(dirname "$0")/setup_safety.py"
        if [[ ! -f "$SETUP_SAFETY" ]]; then
            echo '{"success": false, "error": "Setup safety helper is missing; repair the installation"}'
            exit 0
        fi
        ALIAS_ARGS=(
            "$SETUP_SAFETY" save-aliases
            --target "$ALIAS_FILE"
            --managed-root "$WEB_ROOT"
            --managed-root "$NFA_DIR"
            --direct-write-state-dir "$DIRECT_WRITE_STATE_DIR"
        )
        # Keep the helper's stderr: when sudo itself fails (missing sudoers
        # rule, askpass suppressed by -n) stdout is empty and stderr carries
        # the only real cause.
        ALIAS_ERR_FILE=$(mktemp /tmp/nfa-alias-stderr.XXXXXX 2>/dev/null) || ALIAS_ERR_FILE=''
        ALIAS_RESPONSE=$(printf '%s' "$POST_DATA" | \
            sudo -n -H -u "$NFA_USER" /usr/bin/bash -c \
            'exec python3 "$@"' -- "${ALIAS_ARGS[@]}" 2>"${ALIAS_ERR_FILE:-/dev/null}")
        ALIAS_STATUS=$?
        ALIAS_STDERR=''
        if [[ -n "$ALIAS_ERR_FILE" ]]; then
            ALIAS_STDERR=$(head -c 200 "$ALIAS_ERR_FILE" 2>/dev/null)
            rm -f "$ALIAS_ERR_FILE"
        fi
        if (( ALIAS_STATUS == 0 )); then
            if ! sudo -n chown "${NFA_USER:-nfa}:www-data" "$ALIAS_FILE" 2>/dev/null || \
               ! sudo -n chmod 664 "$ALIAS_FILE" 2>/dev/null; then
                echo '{"success": false, "error": "Aliases were saved but file permissions could not be normalized"}'
            else
                echo "$ALIAS_RESPONSE"
            fi
        elif [[ -n "$ALIAS_RESPONSE" ]]; then
            echo "$ALIAS_RESPONSE"
        else
            # json.dumps keeps the response valid even if stderr contains quotes/backslashes
            python3 - "$ALIAS_STATUS" "$ALIAS_STDERR" <<'PYTHON'
import json, sys
status = sys.argv[1] if len(sys.argv) > 1 else '?'
stderr = (sys.argv[2] if len(sys.argv) > 2 else '').strip()
detail = f': {stderr}' if stderr else ''
print(json.dumps({'success': False, 'error': f'Alias save helper failed (exit {status}){detail}'}))
PYTHON
        fi
        ;;
    *)
        # json.dumps keeps the response valid even if the action contains quotes/backslashes
        python3 - "$ACTION" <<'PYTHON'
import json, sys
action = sys.argv[1] if len(sys.argv) > 1 else ''
print(json.dumps({'success': False, 'error': f'Unknown action: {action}'}))
PYTHON
        ;;
esac
