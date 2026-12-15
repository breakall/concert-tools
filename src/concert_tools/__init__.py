"""Utilities for inspecting and transforming concert bundles."""

from .catalog import scan_patch_bundles
from .comparison import Change, diff_bundles
from .composition import compose_patch
from .concert import ConcertInfo, InspectionIssue, inspect_concert, load_concert_data
from .display import read_embedded_text, synchronize_patch_text
from .enumeration import (
    ChannelStripEntry,
    PatchEntry,
    PluginEntry,
    PluginParameter,
    enrich_parameters,
    enumerate_channel_strips,
    enumerate_parameters,
    enumerate_patches,
    enumerate_plugins,
)
from .health import HealthReport, doctor
from .layout import (
    LayoutControl,
    enumerate_layout_controls,
    extract_layout_controls,
    install_layout_controls,
)
from .manifest import ChannelManifest, PatchManifest, inspect_patch_manifest
from .mappings import (
    ScreenControlMapping,
    copy_screen_control_mapping,
    enumerate_screen_control_mappings,
    install_screen_control_mapping,
    remove_screen_control_mapping,
    retarget_screen_control_mapping,
)
from .parameter_metadata import (
    ParameterMetadataEntry,
    ParameterMetadataTable,
    default_parameter_metadata_roots,
    discover_parameter_metadata,
    load_parameter_metadata,
)
from .patch import PatchInfo, clone_patch, inspect_patch, read_patch_text, rewrite_patch_text
from .validation import ValidationIssue, validate_concert, validate_patch

__all__ = [
    "Change",
    "ChannelManifest",
    "ChannelStripEntry",
    "ConcertInfo",
    "HealthReport",
    "InspectionIssue",
    "LayoutControl",
    "ParameterMetadataEntry",
    "ParameterMetadataTable",
    "PatchEntry",
    "PatchInfo",
    "PatchManifest",
    "PluginEntry",
    "PluginParameter",
    "ScreenControlMapping",
    "ValidationIssue",
    "clone_patch",
    "compose_patch",
    "copy_screen_control_mapping",
    "default_parameter_metadata_roots",
    "diff_bundles",
    "discover_parameter_metadata",
    "doctor",
    "enrich_parameters",
    "enumerate_channel_strips",
    "enumerate_layout_controls",
    "enumerate_parameters",
    "enumerate_patches",
    "enumerate_plugins",
    "enumerate_screen_control_mappings",
    "extract_layout_controls",
    "inspect_concert",
    "inspect_patch",
    "inspect_patch_manifest",
    "install_layout_controls",
    "install_screen_control_mapping",
    "load_concert_data",
    "load_parameter_metadata",
    "read_embedded_text",
    "read_patch_text",
    "remove_screen_control_mapping",
    "retarget_screen_control_mapping",
    "rewrite_patch_text",
    "scan_patch_bundles",
    "synchronize_patch_text",
    "validate_concert",
    "validate_patch",
]
__version__ = "0.1.0"
