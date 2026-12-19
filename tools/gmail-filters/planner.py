"""Classify listed addresses against an exported Gmail filter set (no network, no state)."""

from dataclasses import dataclass, field
import re
import unicodedata

from safe_io import InputError

FILTER_LIMIT = 1000
MAX_ENTRIES = 1000
MAX_LABEL_CHARACTERS = 225
LOCAL_PART = re.compile(r"[a-z0-9+_-]+(?:\.[a-z0-9+_-]+)*", re.ASCII)
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
# Characters that can continue a supported local part or domain when they touch a match.
LOCAL_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789._+-")
DOMAIN_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
# Characters that, before a bare domain, make it part of an address or a longer host.
BARE_DOMAIN_PREFIX_CHARACTERS = DOMAIN_CHARACTERS | {".", "@"}
ACTION_PROPERTIES = frozenset({
    "label", "shouldArchive", "shouldMarkAsRead", "shouldStar", "shouldTrash", "shouldNeverSpam",
    "shouldAlwaysMarkAsImportant", "shouldNeverMarkAsImportant", "smartLabelToApply", "forwardTo",
})
# Gmail exports carry these defaults even when no size condition exists.
DEFAULT_SIZE_PROPERTIES = {"sizeOperator": "s_sl", "sizeUnit": "s_smb"}

IMPORT_NOT_NEEDED = "IMPORT_NOT_NEEDED"
IMPORT_READY = "IMPORT_READY"
ACTION_REQUIRED = "ACTION_REQUIRED"
LIMIT_EXCEEDED = "LIMIT_EXCEEDED"

INSPECT_ONLY_STEPS = [
    "The address was left out of the import XML because existing filters refer to it.",
    "Review the listed existing filters in Gmail and decide whether their behaviour should change.",
    "If the existing behaviour is intended, remove the address from the address list instead.",
    "Export the filters again and rerun this tool after any change.",
]
DOMAIN_WIDE_STEPS = [
    "The address was left out of the import XML because an existing filter applies to its "
    "whole domain.",
    "Review that filter in Gmail and decide whether it should keep applying to the whole domain.",
    "If its behaviour is intended, remove this domain's addresses from the address list instead.",
    "Export the filters again and rerun this tool after any change.",
]


@dataclass(frozen=True)
class AddressDecision:
    """The outcome for one listed address: its class, reason code and the related filters."""

    address: str
    label: str
    classification: str
    reason: str
    related: tuple = ()
    steps: tuple = ()


@dataclass
class Classification:
    """All decisions of one run: additions, decisions needing action and informational items."""

    summary: str
    additions: list = field(default_factory=list)
    actions: list = field(default_factory=list)
    unchanged: list = field(default_factory=list)
    unlisted: list = field(default_factory=list)
    existing_count: int = 0


def normalize_domain(value):
    """Validate an LDH domain name and return it lowercased, raising InputError otherwise."""
    if not isinstance(value, str) or not 1 <= len(value) <= 253 or not value.isascii():
        raise InputError("UNSUPPORTED_ADDRESS")
    lowered = value.lower()
    labels = lowered.split(".")
    if len(labels) < 2 or not all(DOMAIN_LABEL.fullmatch(label) for label in labels):
        raise InputError("UNSUPPORTED_ADDRESS")
    return lowered


def normalize_address(value):
    """Validate an address in the supported subset and return it fully lowercased.

    Gmail matches the `to` condition without regard to case, so the whole
    address, local part included, is compared in lowercase.

    Raises:
        InputError: UNSUPPORTED_ADDRESS when the value is outside the subset.
    """
    # Check ASCII before lowering: some non-ASCII letters, such as KELVIN SIGN, lower to ASCII.
    if (not isinstance(value, str) or not value.isascii() or not 3 <= len(value) <= 254
            or value.count("@") != 1):
        raise InputError("UNSUPPORTED_ADDRESS")
    lowered = value.lower()
    local_part, domain = lowered.split("@")
    if len(local_part) > 64 or not LOCAL_PART.fullmatch(local_part):
        raise InputError("UNSUPPORTED_ADDRESS")
    return local_part + "@" + normalize_domain(domain)


def is_xml_character(character):
    """Return whether a character may appear in XML 1.0 character data."""
    code_point = ord(character)
    return (code_point in (0x9, 0xA, 0xD) or 0x20 <= code_point <= 0xD7FF
            or 0xE000 <= code_point <= 0xFFFD or 0x10000 <= code_point <= 0x10FFFF)


def validate_label(value):
    """Validate a Gmail label name for the address list and the generated XML.

    Raises:
        InputError: INVALID_LABEL for an empty, overlong, padded or non-XML value.
    """
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_LABEL_CHARACTERS
            or value != value.strip()
            or not all(is_xml_character(character)
                       and unicodedata.category(character) != "Cc"
                       for character in value)):
        raise InputError("INVALID_LABEL")
    return value


def validate_address_list(document):
    """Validate a parsed address list and return (domains, {address: label}).

    Raises:
        InputError: With a fixed code for any structural or value problem.
    """
    if (not isinstance(document, dict) or set(document) != {"version", "domains", "entries"}
            or type(document["version"]) is not int or document["version"] != 1
            or not isinstance(document["domains"], list) or not document["domains"]
            or not isinstance(document["entries"], list)):
        raise InputError("INVALID_ADDRESS_LIST")
    if len(document["entries"]) > MAX_ENTRIES:
        raise InputError("TOO_MANY_ADDRESSES")
    domains = [normalize_domain(domain) for domain in document["domains"]]
    if len(set(domains)) != len(domains):
        raise InputError("DUPLICATE_DOMAIN")
    labels = {}
    for entry in document["entries"]:
        if not isinstance(entry, dict) or set(entry) != {"address", "label"}:
            raise InputError("INVALID_ADDRESS_LIST")
        address = normalize_address(entry["address"])
        if address.split("@")[1] not in domains:
            raise InputError("ADDRESS_OUTSIDE_DOMAINS")
        if address in labels:
            raise InputError("DUPLICATE_ADDRESS")
        labels[address] = validate_label(entry["label"])
    return frozenset(domains), labels


def _token_ends(value, end):
    """Return whether a match ending at index `end` of a lowercased value is not continued by a domain."""
    if end == len(value):
        return True
    following = value[end]
    if following == ".":
        # A trailing full stop ends a sentence; a dot followed by a label continues the host.
        return end + 1 == len(value) or not (
            value[end + 1] in DOMAIN_CHARACTERS or not value[end + 1].isascii())
    return following not in DOMAIN_CHARACTERS and following.isascii()


def _starts_token(value, start, continuing):
    """Return whether the character before index `start` cannot continue the match."""
    if start == 0:
        return True
    previous = value[start - 1]
    return previous not in continuing and previous.isascii()


def _occurrences(value, needle):
    """Yield the start index of every occurrence of a lowercase needle in a lowercased value."""
    start = value.find(needle)
    while start != -1:
        yield start
        start = value.find(needle, start + 1)


def mentions_address(value, address):
    """Return whether an address appears as a whole token in a condition value, ignoring case."""
    lowered = value.lower()
    return any(_starts_token(lowered, start, LOCAL_CHARACTERS)
               and _token_ends(lowered, start + len(address))
               for start in _occurrences(lowered, address))


def mentions_whole_domain(value, domain):
    """Return whether a condition value targets a whole domain (`@domain` or the bare domain).

    A specific address in the domain, such as noreply@domain, does not count.
    """
    lowered = value.lower()
    for start in _occurrences(lowered, domain):
        if not _token_ends(lowered, start + len(domain)):
            continue
        if start > 0 and lowered[start - 1] == "@":
            if _starts_token(lowered, start - 1, LOCAL_CHARACTERS):
                return True
        elif _starts_token(lowered, start, BARE_DOMAIN_PREFIX_CHARACTERS):
            return True
    return False


def condition_values(properties):
    """Return the values of every property that is not an action, including unknown names."""
    return [value for name, value in properties.items() if name not in ACTION_PROPERTIES]


def simple_address(properties):
    """Return the lowercased address when the only condition is `to` with one supported address."""
    conditions = {name: value for name, value in properties.items()
                  if name not in ACTION_PROPERTIES
                  and not ("size" not in properties
                           and DEFAULT_SIZE_PROPERTIES.get(name) == value)}
    if set(conditions) != {"to"}:
        return None
    try:
        return normalize_address(conditions["to"])
    except InputError:
        return None


def is_managed(properties):
    """Return whether an entry is a simple `to` filter whose only action is `label`."""
    return (simple_address(properties) is not None
            and {name for name in properties if name in ACTION_PROPERTIES} == {"label"})


def _decide(address, label, entries):
    """Classify one listed address against all exported entries, following the plan's ordered rows."""
    domain = address.split("@")[1]
    simple = [properties for properties in entries if simple_address(properties) == address]
    complex_mentions = [properties for properties in entries
                        if simple_address(properties) is None
                        and any(mentions_address(value, address)
                                for value in condition_values(properties))]
    if complex_mentions:
        return AddressDecision(address, label, "C3", "COMPLEX_FILTER_MENTIONS_ADDRESS",
                               tuple(complex_mentions), tuple(INSPECT_ONLY_STEPS))
    domain_wide = [properties for properties in entries
                   if simple_address(properties) is None
                   and any(mentions_whole_domain(value, domain)
                           for value in condition_values(properties))]
    if domain_wide:
        return AddressDecision(address, label, "C3", "DOMAIN_WIDE_FILTER",
                               tuple(domain_wide), tuple(DOMAIN_WIDE_STEPS))
    unmanaged = [properties for properties in simple if not is_managed(properties)]
    if unmanaged:
        return AddressDecision(address, label, "C3", "OTHER_ACTIONS_FOR_ADDRESS",
                               tuple(simple), tuple(INSPECT_ONLY_STEPS))
    existing_labels = [properties["label"] for properties in simple]
    if not existing_labels:
        return AddressDecision(address, label, "C2", "MISSING")
    if existing_labels == [label]:
        return AddressDecision(address, label, "C1", "PRESENT")
    if all(existing_label == label for existing_label in existing_labels):
        extra = len(existing_labels) - 1
        steps = (f"In Gmail, delete {extra} of the {len(existing_labels)} identical filters "
                 "for this address so that exactly one remains.",
                 "Export the filters again and rerun this tool.")
        return AddressDecision(address, label, "C5", "DUPLICATE_FILTERS", tuple(simple), steps)
    if len(existing_labels) == 1:
        steps = ("In Gmail, edit the filter for this address so that it applies the listed "
                 "label instead of the existing one, or delete it.",
                 "Export the filters again and rerun this tool; a deleted filter will then "
                 "be offered for import.")
        return AddressDecision(address, label, "C4", "LABEL_DIFFERS", tuple(simple), steps)
    return AddressDecision(address, label, "C3", "CONFLICTING_LABELS",
                           tuple(simple), tuple(INSPECT_ONLY_STEPS))


def classify(entries, domains, labels):
    """Classify every listed address and return the run's Classification.

    Args:
        entries: Property dictionaries of the exported filters.
        domains: The listed domains.
        labels: {address: label} from the address list.
    """
    result = Classification(summary=IMPORT_NOT_NEEDED, existing_count=len(entries))
    for address in sorted(labels):
        decision = _decide(address, labels[address], entries)
        if decision.classification == "C2":
            result.additions.append(decision)
        elif decision.classification == "C1":
            result.unchanged.append(decision)
        else:
            result.actions.append(decision)
    listed = set(labels)
    unlisted = []
    for properties in entries:
        address = simple_address(properties)
        if (address is not None and is_managed(properties) and address not in listed
                and address.split("@")[1] in domains):
            unlisted.append((address, properties))
    # Every matching filter is listed, duplicates included, in address order.
    result.unlisted = [properties for _, properties in
                       sorted(unlisted, key=lambda pair: pair[0])]
    if len(entries) + len(result.additions) > FILTER_LIMIT:
        result.summary = LIMIT_EXCEEDED
    elif result.actions:
        result.summary = ACTION_REQUIRED
    elif result.additions:
        result.summary = IMPORT_READY
    return result
