import base64
import json
import math
import os
import tempfile

from qgis.PyQt.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt, QUrl
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon, QImage, QPainter
from qgis.PyQt.QtWidgets import (QAction, QApplication, QComboBox, QDialog,
                                 QDialogButtonBox, QFormLayout, QMessageBox,
                                 QSpinBox)
from qgis.core import (NULL, Qgis, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsDistanceArea,
                       QgsMapRendererSequentialJob, QgsMapSettings,
                       QgsMessageLog, QgsPointXY, QgsProject, QgsRasterLayer)
from qgis.gui import QgsFieldComboBox, QgsMapLayerComboBox
try:
    from qgis.core import QgsMapLayerProxyModel
except ImportError:
    from qgis.gui import QgsMapLayerProxyModel

TITLE = 'Design 3D Viewer'
ICON_PATH = os.path.join(os.path.dirname(__file__), 'icon.png')

BASEMAP_PRESETS = [
    ('Selected QGIS basemap layer', None),
    ('OpenStreetMap Standard',
     'type=xyz&url=https://tile.openstreetmap.org/{z}/{x}/{y}.png&zmax=19&zmin=0'),
    ('Esri World Imagery (Satellite)',
     'type=xyz&url=https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}&zmax=19&zmin=0'),
    ('Esri World Topographic',
     'type=xyz&url=https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}&zmax=19&zmin=0'),
    ('CartoDB Positron (Light)',
     'type=xyz&url=https://basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png&zmax=19&zmin=0'),
    ('CartoDB Dark Matter',
     'type=xyz&url=https://basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png&zmax=19&zmin=0'),
    ('None', None),
]


class ViewerDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        if os.path.exists(ICON_PATH):
            self.setWindowIcon(QIcon(ICON_PATH))
        self.setMinimumWidth(390)
        form = QFormLayout(self)

        self.dem = QgsMapLayerComboBox()
        self.dem.setFilters(QgsMapLayerProxyModel.Filter.RasterLayer)
        form.addRow('DEM layer', self.dem)

        self.overlay = QgsMapLayerComboBox()
        form.addRow('Design / overlay layer', self.overlay)

        self.basemap_preset = QComboBox()
        for label, _ in BASEMAP_PRESETS:
            self.basemap_preset.addItem(label)
        form.addRow('Basemap (clipped to DEM)', self.basemap_preset)

        self.basemap_layer = QgsMapLayerComboBox()
        self.basemap_layer.setAllowEmptyLayer(True)
        self.basemap_layer.setLayer(None)
        form.addRow('QGIS basemap layer', self.basemap_layer)
        self.basemap_preset.currentIndexChanged.connect(self._toggle_basemap_combo)

        self.pins = QgsMapLayerComboBox()
        self.pins.setFilters(QgsMapLayerProxyModel.Filter.PointLayer)
        self.pins.setAllowEmptyLayer(True)
        form.addRow('Location points (optional)', self.pins)

        self.name_field = QgsFieldComboBox()
        form.addRow('Name field', self.name_field)
        self.pins.layerChanged.connect(self.name_field.setLayer)
        self.pins.setLayer(None)

        self.mesh = QSpinBox()
        self.mesh.setRange(50, 1500)
        self.mesh.setValue(600)
        form.addRow('Terrain detail (auto-native)', self.mesh)
        self.dem.layerChanged.connect(self._sync_dem_detail)
        self._sync_dem_detail(self.dem.currentLayer())

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Open 3D view')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _toggle_basemap_combo(self, index):
        self.basemap_layer.setEnabled(index == 0)

    def _sync_dem_detail(self, layer):
        if isinstance(layer, QgsRasterLayer) and layer.isValid():
            native_longest = max(layer.width(), layer.height())
            if native_longest > 0:
                self.mesh.setValue(max(50, min(1500, native_longest)))


def grid_size(width, height, longest):
    """Columns and rows with the longest side equal to `longest`."""
    if width >= height:
        return longest, max(2, int(round(longest * height / width)))
    return max(2, int(round(longest * width / height))), longest


def native_raster_longest(layer, dem):
    """Calculate 1:1 native pixel resolution (up to 8192 px) covering the DEM extent."""
    if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
        return 4096
    upx = layer.rasterUnitsPerPixelX()
    upy = layer.rasterUnitsPerPixelY()
    if upx <= 0 or upy <= 0 or layer.width() <= 0 or layer.height() <= 0:
        return 4096

    extent = dem.extent()
    try:
        if layer.crs().isValid() and dem.crs().isValid() and layer.crs() != dem.crs():
            xform = QgsCoordinateTransform(dem.crs(), layer.crs(),
                                           QgsProject.instance().transformContext())
            extent = xform.transformBoundingBox(extent)
    except Exception as exc:
        QgsMessageLog.logMessage(
            f'Extent transform skipped: {exc}',
            TITLE,
            Qgis.MessageLevel.Warning,
        )

    px_w = abs(extent.width() / upx)
    px_h = abs(extent.height() / upy)
    longest = int(math.ceil(max(px_w, px_h)))
    return max(2048, min(8192, longest))


def read_dem(layer, detail):
    extent = layer.extent()
    if extent.width() <= 0 or extent.height() <= 0:
        raise ValueError('The DEM layer has an invalid or empty extent.')

    nx, ny = grid_size(extent.width(), extent.height(), detail)
    block = layer.dataProvider().block(1, extent, nx, ny)
    if block is None or not block.isValid():
        raise ValueError('Could not read elevation data from the selected DEM layer.')

    heights = []
    for row in range(ny):
        for col in range(nx):
            value = None
            if not block.isNoData(row, col):
                v = block.value(row, col)
                if math.isfinite(v):
                    value = round(v, 3)
            heights.append(value)
    if all(h is None for h in heights):
        raise ValueError('The DEM has no valid elevation values.')

    data = {'nx': nx, 'ny': ny, 'z': heights}
    data.update(geo_info(layer))
    return data


def geo_info(layer):
    """Ground size in metres, map coordinates, lat/lon grid and true north."""
    extent, crs = layer.extent(), layer.crs()
    x0, x1 = extent.xMinimum(), extent.xMaximum()
    y0, y1 = extent.yMinimum(), extent.yMaximum()
    info = {'width': extent.width(), 'height': extent.height(),
            'extent': [x0, y0, x1, y1], 'crs': crs.authid(),
            'lonlat': None, 'north': 0}
    if not crs.isValid():
        return info

    project = QgsProject.instance()
    transform_ctx = project.transformContext()
    centre = extent.center()
    ruler = QgsDistanceArea()
    ruler.setSourceCrs(crs, transform_ctx)
    ruler.setEllipsoid('WGS84')
    info['width'] = ruler.measureLine(QgsPointXY(x0, centre.y()),
                                      QgsPointXY(x1, centre.y()))
    info['height'] = ruler.measureLine(QgsPointXY(centre.x(), y0),
                                       QgsPointXY(centre.x(), y1))

    wgs84 = QgsCoordinateReferenceSystem('EPSG:4326')
    to_wgs84 = QgsCoordinateTransform(crs, wgs84, transform_ctx)
    grid = []
    for j in range(11):
        for i in range(11):
            p = to_wgs84.transform(QgsPointXY(x0 + (x1 - x0) * i / 10,
                                              y1 - (y1 - y0) * j / 10))
            grid.append([p.x(), p.y()])
    info['lonlat'] = grid

    middle = to_wgs84.transform(centre)
    north = QgsCoordinateTransform(wgs84, crs, transform_ctx).transform(
        QgsPointXY(middle.x(), middle.y() + 0.001))
    info['north'] = math.atan2(north.x() - centre.x(), north.y() - centre.y())
    return info


def render_clipped_layer(layer, dem, dem_mask=None):
    """Render layer at maximum native resolution, reprojected and clipped to the DEM."""
    extent = dem.extent()
    longest = native_raster_longest(layer, dem)
    w, h = grid_size(extent.width(), extent.height(), longest)

    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setTransformContext(QgsProject.instance().transformContext())
    settings.setDestinationCrs(dem.crs())
    settings.setExtent(extent)
    settings.setOutputSize(QSize(w, h))
    settings.setOutputDpi(300)
    settings.setBackgroundColor(QColor(0, 0, 0, 0))

    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()

    image = job.renderedImage()
    if dem_mask is not None:
        scaled_mask = dem_mask.scaled(
            w, h,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        painter = QPainter(image)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        painter.drawImage(0, 0, scaled_mask)
        painter.end()

    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buf, 'PNG'):
        raise ValueError('Failed to render layer image to PNG.')
    return 'data:image/png;base64,' + bytes(data.toBase64()).decode('ascii')


def build_dem_mask(nx, ny, heights):
    """Create an alpha mask matching valid (non-NoData) DEM cells."""
    mask_bytes = bytearray(255 if h is not None else 0 for h in heights)
    mask_img = QImage(mask_bytes, nx, ny, nx, QImage.Format.Format_Alpha8)
    return mask_img.copy()


def read_pins(layer, field, dem):
    """Named points as fractions (u from left, v from top) of the DEM extent."""
    extent = dem.extent()
    if extent.width() <= 0 or extent.height() <= 0:
        return []

    transform = QgsCoordinateTransform(layer.crs(), dem.crs(),
                                       QgsProject.instance().transformContext())
    pins = []
    for feature in layer.getFeatures():
        geometry = feature.geometry()
        if geometry is None or geometry.isNull() or geometry.isEmpty():
            continue
        centroid = geometry.centroid()
        if centroid is None or centroid.isNull():
            continue
        point = transform.transform(centroid.asPoint())
        u = (point.x() - extent.xMinimum()) / extent.width()
        v = (extent.yMaximum() - point.y()) / extent.height()
        value = feature[field]
        if 0 <= u <= 1 and 0 <= v <= 1 and value is not None and value != NULL:
            pins.append({'u': u, 'v': v, 'name': str(value)})
    return pins


class Design3DViewer:
    def __init__(self, iface):
        self.iface = iface
        self.action = None

    def initGui(self):
        icon = QIcon(ICON_PATH) if os.path.exists(ICON_PATH) else QIcon()
        self.action = QAction(icon, TITLE, self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu(TITLE, self.action)

    def unload(self):
        self.iface.removeToolBarIcon(self.action)
        self.iface.removePluginMenu(TITLE, self.action)

    def run(self):
        dialog = ViewerDialog(self.iface.mainWindow())
        if not dialog.exec():
            return
        dem = dialog.dem.currentLayer()
        overlay = dialog.overlay.currentLayer()
        if dem is None or overlay is None:
            QMessageBox.warning(self.iface.mainWindow(), TITLE,
                                'Load a DEM and an overlay layer first.')
            return

        pin_layer = dialog.pins.currentLayer()
        field = dialog.name_field.currentField()
        if pin_layer is not None and not field:
            QMessageBox.warning(self.iface.mainWindow(), TITLE,
                                'Choose the field that holds the location names.')
            return

        preset_idx = dialog.basemap_preset.currentIndex()
        preset_name, preset_uri = BASEMAP_PRESETS[preset_idx]
        basemap_layer = dialog.basemap_layer.currentLayer() if preset_idx == 0 else None

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            path = self.export(dem, overlay, dialog.mesh.value(),
                               pin_layer, field, basemap_layer,
                               preset_name, preset_uri)
        except Exception as error:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self.iface.mainWindow(), TITLE, str(error))
            return
        QApplication.restoreOverrideCursor()
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def export(self, dem, overlay, detail, pin_layer=None, field='',
               basemap_layer=None, preset_name='None', preset_uri=None):
        data = read_dem(dem, detail)
        dem_mask = build_dem_mask(data['nx'], data['ny'], data['z'])

        data['texture'] = render_clipped_layer(overlay, dem, dem_mask)
        data['basemap'] = None
        data['basemapName'] = preset_name

        if basemap_layer is not None:
            data['basemap'] = render_clipped_layer(basemap_layer, dem, dem_mask)
            data['basemapName'] = basemap_layer.name()
        elif preset_uri:
            xyz_layer = QgsRasterLayer(preset_uri, preset_name, 'wms')
            if xyz_layer.isValid():
                data['basemap'] = render_clipped_layer(xyz_layer, dem, dem_mask)

        if os.path.exists(ICON_PATH):
            with open(ICON_PATH, 'rb') as img_f:
                data['logo'] = 'data:image/png;base64,' + base64.b64encode(img_f.read()).decode('ascii')

        data['pins'] = read_pins(pin_layer, field, dem) if pin_layer is not None else []

        template = os.path.join(os.path.dirname(__file__), 'viewer.html')
        with open(template, encoding='utf-8') as f:
            html = f.read()

        handle, path = tempfile.mkstemp(prefix='design3d_', suffix='.html')
        with os.fdopen(handle, 'w', encoding='utf-8') as f:
            f.write(html.replace('/*DATA*/null', json.dumps(data).replace('<', '\\u003c')))
        return path