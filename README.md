# Design 3D Viewer (QGIS Plugin)

Interactive WebGL 3D terrain and design/overlay viewer for QGIS 3.14+.

## Features
- Drapes high-resolution design/overlay layers and DEM-clipped basemaps onto 3D terrain meshes
- Per-item text and font styling (computer monospace, sans-serif, serif, custom colors, and badges)
- 3D distance/slope, surface area, elevation profile (with CSV export), line-of-sight, and viewshed analysis
- NOAA solar position and terrain shadow simulation
- Standalone single-file HTML export for sharing on phones and browsers without GIS files

## Usage
1. Load a DEM raster layer and an overlay layer in QGIS.
2. Click the **Design 3D Viewer** icon on the Plugins toolbar.
3. Choose your DEM, overlay, optional clipped basemap, and optional point labels, then click **Open 3D view**.
