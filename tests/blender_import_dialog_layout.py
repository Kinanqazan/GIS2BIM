import bpy, addon_utils, importlib, pathlib, sys
from types import SimpleNamespace
from unittest.mock import patch
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root.parent))
assert addon_utils.enable(root.name, default_set=True)
m=importlib.import_module(root.name+'.operators.io_import_shp')

class Layout:
    def __init__(self, path=(), events=None):
        self.path=path
        self.events=events if events is not None else []
        self.child=0
    def _child(self, kind):
        self.child+=1
        return Layout(self.path+((kind,self.child),),self.events)
    def box(self): return self._child('box')
    def row(self, **kw): return self._child('row')
    def column(self, **kw): return self._child('column')
    def split(self, **kw): return self._child('split')
    def prop(self, operator, name, **kw): self.events.append(('prop',name,self.path,kw))
    def label(self, **kw): self.events.append(('label',kw.get('text',''),self.path,kw))
    def separator(self): pass

def render(extrude, point, gap, source, color, gpkg):
    layout=Layout()
    op=SimpleNamespace(layout=layout, vertsElevSource='MANUAL', pointMarkers=point,
        useFieldExtrude=extrude, fieldExtrudeName=source, extrusionChoice=source if extrude else '__NONE__', useVerticalGap=gap,
        separateObjects=True, useFieldName=True, useRandomColor=True, colorSource=color,
        assignIFC=True, georefIFC=True, crsPreview='', perLayerSettings=False, layerSettings=[])
    m._batch_files=[str(root/'test-data'/'Autobahn1_KBS9933.gpkg')+'|layer=Autobahn1'] if gpkg else ['example.shp']
    with patch.object(m,'GeoScene'), patch.object(m,'_draw_ifc_crs'), patch.object(m,'_draw_crs_preview'):
        m.IMPORTGIS_OT_shapefile_batch_props_dialog.draw(op,SimpleNamespace(scene=bpy.context.scene))
    return layout.events

events=render(True,True,True,'__MANUAL__','QGIS',True)
props={name:path for kind,name,path,kw in events if kind=='prop'}
assert 'ifcClass' in props and 'ifcPredefinedType' not in props and 'ifcUserDefinedType' not in props
assert all(name in props for name in ('pointMarkers','pointMarkerDiameter','extrusionChoice','manualExtrusion','extrusionAxis','useVerticalGap','verticalGap','colorSource'))
assert props['pointMarkers'][:1] == props['extrusionChoice'][:1] == props['useVerticalGap'][:1]
assert props['pointMarkers'] != props['extrusionChoice'] != props['useVerticalGap']
assert props['manualExtrusion'] == props['extrusionAxis']
assert props['extrusionAxis'][:-1] == props['extrusionChoice']
assert not next(kw for kind,name,path,kw in events if kind=='prop' and name=='extrusionAxis').get('expand', False)
assert 'fieldColorName' not in props and 'psetName' not in props
labels=[name for kind,name,path,kw in events if kind=='label']
assert labels == ['Geometry','Extrusion','Objects and appearance','0 / 0 selected'], labels
events=render(True,False,False,'HEIGHT','RANDOM',False)
names=[name for kind,name,path,kw in events if kind=='prop']
assert 'extrusionChoice' in names and 'manualExtrusion' not in names and 'fieldColorName' in names and 'psetName' in names
events=render(False,False,False,'__MANUAL__','RANDOM',False)
names=[name for kind,name,path,kw in events if kind=='prop']
assert 'extrusionChoice' in names and 'manualExtrusion' not in names and 'verticalGap' not in names
layout=Layout()
item=SimpleNamespace(filepath=str(root/'test-data'/'Autobahn1_KBS9933.gpkg')+'|layer=Autobahn1',
    enabled=True, showOverrides=False, overrideIfc=False, overrideName=False,
    overrideExtrusion=False, overrideMarkers=False, overrideMarkerDiameter=False, overrideColor=False)
op=SimpleNamespace(layout=layout, vertsElevSource='MANUAL', useVerticalGap=False,
    pointMarkers=True, useFieldExtrude=False, extrusionChoice='__NONE__',
    separateObjects=True, useFieldName=False, useRandomColor=False, assignIFC=True,
    georefIFC=True, crsPreview='', perLayerSettings=True, layerSettings=[item])
m._batch_files=[item.filepath]
op.perLayerSettings=False
with patch.object(m,'GeoScene'), patch.object(m,'_draw_ifc_crs'), patch.object(m,'_draw_crs_preview'):
    m.IMPORTGIS_OT_shapefile_batch_props_dialog.draw(op,SimpleNamespace(scene=bpy.context.scene))
assert not any(kind == 'prop' and name == 'enabled' for kind,name,path,kw in layout.events)
assert not any(kind == 'label' and name == 'Autobahn1' for kind,name,path,kw in layout.events)
assert any(kind == 'label' and name == '1 / 1 selected' for kind,name,path,kw in layout.events)
layout=Layout()
op.layout=layout
op.perLayerSettings=True
with patch.object(m,'GeoScene'), patch.object(m,'_draw_ifc_crs'), patch.object(m,'_draw_crs_preview'):
    m.IMPORTGIS_OT_shapefile_batch_props_dialog.draw(op,SimpleNamespace(scene=bpy.context.scene))
props=[name for kind,name,path,kw in layout.events if kind=='prop']
assert 'perLayerSettings' in props and 'enabled' in props and 'showOverrides' in props and 'ifcClass' in props
assert 'ifcPredefinedType' not in props and 'ifcUserDefinedType' not in props
assert 'overrideIfc' not in props and 'overrideMarkerDiameter' not in props
item.showOverrides=True
item.overrideMarkerDiameter=True
layout=Layout()
op.layout=layout
with patch.object(m,'GeoScene'), patch.object(m,'_draw_ifc_crs'), patch.object(m,'_draw_crs_preview'):
    m.IMPORTGIS_OT_shapefile_batch_props_dialog.draw(op,SimpleNamespace(scene=bpy.context.scene))
props=[name for kind,name,path,kw in layout.events if kind=='prop']
assert 'overrideMarkerDiameter' in props and 'pointMarkerDiameter' in props
assert 'pointMarkers' in props
layout=Layout()
crs=SimpleNamespace(layout=layout, projectCRS='EPSG:32629', placementMode='MAP',
    crsPreview='["EPSG:4326: EPSG:4326 (100%)", "1 file(s)"]',
    crsMatches='[["EPSG:4326", 100]]', suggestedCRS='', targetCRS='', overrideTarget=False,
    showCRSDetails=False)
m._draw_ifc_crs(crs)
assert not any(kind == 'prop' and name == 'confirmCRS' for kind,name,path,kw in layout.events)
assert not any(kind == 'label' and name == '1 file(s)' for kind,name,path,kw in layout.events)
assert not any(kind == 'prop' and name == 'showCRSDetails' for kind,name,path,kw in layout.events)
assert any(kind == 'label' and name == 'Source: EPSG:4326' for kind,name,path,kw in layout.events)
assert any(kind == 'label' and name == 'Existing IFC CRS: EPSG:32629' for kind,name,path,kw in layout.events)
crs.crsMatches='[["EPSG:4326", 70]]'
crs.showCRSDetails=True
layout=Layout()
crs.layout=layout
m._draw_ifc_crs(crs)
assert any(kind == 'prop' and name == 'confirmCRS' for kind,name,path,kw in layout.events)
assert any(kind == 'prop' and name == 'showCRSDetails' for kind,name,path,kw in layout.events)
assert any(kind == 'label' and name == 'EPSG:4326: EPSG:4326 (100%)' for kind,name,path,kw in layout.events)
assert not any(kind == 'label' and name == '1 file(s)' for kind,name,path,kw in layout.events)
crs.crsMatches='[["EPSG:4326", 100]]'
layout=Layout()
m._draw_crs_preview(layout, crs.crsPreview, crs)
assert any(kind == 'label' and name == 'Source: EPSG:4326' for kind,name,path,kw in layout.events)
assert not any(kind == 'prop' and name == 'showCRSDetails' for kind,name,path,kw in layout.events)
print('IMPORT_DIALOG_LAYOUT_OK')
