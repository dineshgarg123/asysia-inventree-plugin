# Release notes

## v0.1.0-beta.1 (0.1.0b1)

First public beta candidate of ASYSIA Inventory Intelligence for InvenTree 1.7.7.

- Compare conventional and empirical safety stock and inspect projected balances through two authenticated GET endpoints.
- Configure a trusted snapshot provider or use the packaged history factory with site-specific grants and user-bound read clients.
- Validate scope, audit identity, counted pagination, verified lead time and history coverage before returning planning results.
- Install a wheel independently of the development checkout. No inventory migrations or additional runtime packages are required.

### Upgrade from development builds

The slug remains `asysia-inventory`. Replace any bare snapshot return with an `AuthorizedSnapshot`. Import the history factory from `asysia_inventory.history_provider`. Replace the development-only lead-time flag with verified lead-time data. A public assumption may be supplied in `lead_time_assumption`. Use the same package version for all host processes.

### Known limitations

Site authorization and data mapping must be configured locally. The package cannot certify the provenance of a stock aggregate. The history adapter requires a stable, strictly ordered source with complete timestamps and unambiguous shipment linkage. Sites with incompatible audit responses should supply a validated daily series. No inventory coverage ratio, purchasing automation or model performance guarantee is provided.
