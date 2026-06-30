# Wup - DALI 4Net

Home Assistant custom integration for [Lunatone DALI 4Net](https://www.lunatone.com/) — a Modbus TCP gateway for up to 4 DALI bus lines.

## Features

- Control DALI individual addresses, groups, and broadcast
- Logarithmic brightness scale matching DALI standard
- State polling via DALI 4Net's built-in bus polling (registers 9000+)
- Automatic polling enable on startup
- Immediate UI feedback with optimistic state on command
- Fault monitoring: lamp failure, gear failure, communication error, power cycle
- Configurable default on-level per light
- Auto-generated unique IDs

## Installation via HACS

1. Add this repository as a custom repository in HACS (Integration category)
2. Install "Wup - DALI 4Net"
3. Restart Home Assistant

## Manual Installation

Copy `custom_components/wup_dali4net/` to your HA `config/custom_components/` directory and restart.

## Configuration

```yaml
light:
  - platform: wup_dali4net
    host: 192.168.1.100      # DALI 4Net IP
    port: 502                 # optional, default 502
    name: office_dali         # optional, used in unique_id
    lights:
      - name: "Kitchen"
        dali_line: 3          # DALI line 0-3
        address: G0           # A0-A63 (individual), G0-G15 (group), broadcast
        poll_address: A0      # optional: individual address to read state from
        default_level: 55     # optional: on-level percent, default 55
```

## Address formats

| Format | Description |
|--------|-------------|
| `A0`–`A63` | Individual DALI short address |
| `G0`–`G15` | DALI group address |
| `broadcast` | All devices on the line |

## Fault attributes

When `poll_address` is set, the following attributes are available on the entity:

| Attribute | Description |
|-----------|-------------|
| `lamp_failure` | Lamp/LED failure detected |
| `gear_failure` | Ballast/driver failure |
| `comm_error` | Device not responding to DALI poll |
| `power_cycle` | Device lost power since last poll |

## Requirements

- Lunatone DALI 4Net device (article no. 22176666)
- `pyModbusTCP >= 0.3.0` (installed automatically)

---

Built with [Claude Code](https://claude.ai/code)
