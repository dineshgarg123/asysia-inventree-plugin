# ASYSIA Inventory Intelligence — Beta Testing Guide

**Version:** 0.1.0b1  
**Status:** Public Beta  
**Tested with:** InvenTree 1.7.7  
**License:** MIT

## 1. About ASYSIA

ASYSIA Inventory Intelligence is an open-source, read-only plugin for InvenTree.

It helps users evaluate inventory planning risks through:

- Conventional and empirical safety-stock estimates
- Historical demand analysis
- Inventory balance projections
- Estimated stockout dates
- Confidence indicators and planning assumptions

The plugin does not modify inventory balances, generate purchase orders, or execute replenishment decisions.

## 2. Who Should Test It?

We welcome feedback from:

- InvenTree administrators
- Inventory and manufacturing professionals
- Python developers
- Supply chain planning practitioners
- Open-source contributors

The current beta is most suitable for technical users who can configure InvenTree server plugins.

## 3. Installation

Install ASYSIA in the Python environment used by your InvenTree server:

```bash
python -m pip install asysia-inventree-plugin==0.1.0b1
```

Verify installation:

```bash
python -m pip show asysia-inventree-plugin
```

Expected version: `0.1.0b1`.

**Important:** Installing the Python package alone does not activate the plugin or connect it to inventory data.

## 4. Configuration

Before using ASYSIA:

1. Ensure InvenTree plugin discovery is enabled.
2. Configure a trusted, server-side `ASYSIA_AUTHORIZED_SNAPSHOT` provider.
3. Ensure the provider enforces user, part, and location permissions.
4. Activate ASYSIA Inventory Intelligence in your InvenTree installation.
5. Verify the prediction and projection endpoints using authorized test data.

The snapshot provider must supply validated inventory balances, complete demand history, planning horizons, and lead-time information.

Detailed configuration requirements and sample provider contracts are available in the project's README.

**Never use production inventory credentials or sensitive business data in public bug reports.** Test in a development or staging environment first.

## 5. Test the Features

With an authorized test user and configured snapshot provider, evaluate:

- Whether safety-stock estimates are returned correctly
- Whether stockout projections reflect the supplied data
- Whether results contain meaningful assumptions and confidence indicators
- Whether unauthorized access is rejected
- Whether the plugin leaves inventory and order records unchanged

Prediction endpoint:

`GET /plugin/asysia-inventory/parts/{id}/prediction/`

Projection endpoint:

`GET /plugin/asysia-inventory/parts/{id}/projection/`

Use authenticated requests and a valid part ID.

## 6. Report Your Results

Please share:

- InvenTree version
- Python version
- Installation and configuration experience
- Whether both API endpoints worked
- Any errors, unexpected results, or improvement suggestions

Do not publish access tokens, passwords, private inventory data, or sensitive log contents.

If you successfully test ASYSIA in your own environment, please mention that in your feedback. This helps us distinguish real installations from downloads.

## 7. Links and Support

**GitHub:**  
https://github.com/dineshgarg123/asysia-inventree-plugin

**PyPI:**  
https://pypi.org/project/asysia-inventree-plugin/

**Issues and feedback:**  
https://github.com/dineshgarg123/asysia-inventree-plugin/issues

**InvenTree community discussion:**  
https://github.com/inventree/InvenTree/discussions/13613

Thank you for helping improve ASYSIA Inventory Intelligence.
