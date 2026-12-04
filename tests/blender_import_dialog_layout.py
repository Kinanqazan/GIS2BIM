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
assert props['pointMarkers'][:2] == props['extrusionChoice'][:2] == props['useVerticalGap'][:2]
assert 'fieldColorName' not in props and 'psetName' not in props
labels=[name for kind,name,path,kw in events if kind=='label']
assert labels == ['Geometry','Objects and appearance','GeoPackage layers','0 of 0 layers selected'], labels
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
assert any(kind == 'label' and name == '1 of 1 layers selected' for kind,name,path,kw in layout.events)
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
print('IMPORT_DIALOG_LAYOUT_OK')
