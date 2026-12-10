# Create a CMIP6 catalog from an inventory

Run from the repository root after exporting an inventory:

```sh
c3s-data-pool build-catalog \
  --config config/dkrz.toml --collection c3s-cmip6 \
  --inventory catalogs/c3s-cmip6-inventory-20261210.csv \
  --output catalogs/c3s-cmip6_v20261210.csv.gz
```

This command creates a **candidate catalog of available files**, not a declaration
that the requested datasets are complete or that the catalog is ready to publish.
It runs locally without traversing Lustre, opening NetCDF files or running
LimScaup. The existing catalog may be downloaded once into the normal cache.
No Slurm job or `--apply` is required: only a new metadata file and log are written.

## Schema and metadata

- The collection's `target` is stripped from absolute inventory paths. `source`
  is not used. Inventory rows must stay within that root.
- The collection's `catalog` is the metadata template. Column names and order,
  including additional columns, are retained exactly.
- The initial converter supports the CMIP6 nine-directory layout, including an
  explicit `vYYYYMMDD` version, and NetCDF files. Other layouts are rejected.
- `ds_id` and the CMIP6 facets are derived from the relative versioned directory.
  The template supplies the dataset ID namespace and `mip_era` value. For the
  current published C3S-CMIP6 template these are both `c3s-cmip6`, not `CMIP6`.
- Sizes come from the inventory. They are indexed values, not newly verified
  sizes; the inventory's snapshot dates are logged. A prior successful sample
  check supports their interpretation as byte sizes, without verifying every file.
- An exact path match with an unchanged size reuses the template's other fields,
  including its precise time coordinates, bounding box and level values. This
  assumes the existing template metadata is correct; matching size is not a checksum.
- For new paths or changed sizes, fields not derivable from the path stay blank.
  The converter does not invent time coordinates from filename ranges, copy
  spatial metadata from unrelated datasets, or inspect NetCDF headers.
- The first five unresolved rows are logged as examples, followed by aggregate
  counts of reused, new, changed and unresolved rows. Empty values already in the
  template are retained; they are not automatically filled.

All inventory versions are retained in inventory order. There is no automatic
latest-version selection or filtering against the requested dataset list yet.
Rows absent from the inventory are absent from the new candidate, even if they
were in the template. Zero-byte rows remain visible and produce a warning, so
they can be investigated rather than silently omitted.

## Options and failure behavior

Without config, specify `--target ROOT --template EXISTING.csv.gz`. Local template
paths may use `.csv` or `.csv.gz`; HTTPS templates use `.csv.gz`. An explicit
`--template` overrides the configured catalog. `--cache-dir` and
`--refresh-catalog` behave like the other catalog commands. Use `--log-file PATH`,
`--silent`, `--verbose` or `--batch` for output control.

Output must be a new `.csv` or `.csv.gz` outside the data subtree. Existing files
and symlinks are never replaced. Config, template, inventory and data files remain
unchanged. Duplicate inventory paths, malformed rows, invalid scopes, conflicting
template rows, inconsistent dataset IDs/facets and empty inputs cause failure.
Successful output is published atomically; failed or interrupted conversions
discard their temporary output and return non-zero.

Exit zero means the conversion succeeded. **Metadata gaps and zero-byte files are
warnings and require review**, even when the command exits zero. Dataset-list
comparison and metadata enrichment are separate subsequent steps; no catalog is
uploaded and `c3s.yaml` is not changed by this command.
