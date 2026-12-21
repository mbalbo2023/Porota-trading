"""Regression guards for per-cut duplicate family evidence parsing."""
from unittest.mock import patch
from rc6_shadow_runtime import families as f
from test_rc6_shadow_family_runtime import AT, fixture_db, instrument

def test_quote_input_does_not_flatten_unused_original_view():
    raw={'ticker':'A','instrument_type':'ACCIONES','metadata':{'ratio':2}}
    with patch.object(f,'_views',wraps=f._views) as views:
        rows=f._FieldRows([raw],{})
        result=f._quote(rows,AT)
        assert result['status']=='NO_VERIFICADO'
        assert result['field_provenance']['price']['value'] is None
        # _quote normalizes raw rows, here none have quote fields, so neither
        # original nor normalized nested view needs to be traversed.
        assert views.call_count==0
        assert tuple(rows.field_views)==tuple(f._views(raw))
        count=views.call_count
        # Reusing these rows within a family stage does not re-flatten.
        f._field('ratio',rows,at=AT,static=True,numeric=True)
        assert views.call_count==count

def test_cedears_share_one_clock_computation_but_not_mutable_record(tmp_path):
    catalog=[instrument('A','CEDEARS'),instrument('B','CEDEARS'),instrument('C','ACCIONES')]
    db=fixture_db(tmp_path,catalog)
    with patch.object(f,'calendar_status',wraps=f.calendar_status) as clock:
        report=f.family_reports(db,as_of=AT,catalog=catalog,compact_missing=True)
        assert clock.call_count==1
    a,b=[row['handler_result']['cedear_features']['underlying_us_session'] for row in report['instruments'][:2]]
    assert a==b and a is not b
    assert report['catalog_preserved']
    assert next(row for row in report['families'] if row['family']=='CEDEARS')['dispatch_count']==2

def test_field_alias_precedence_and_zero_are_preserved():
    # _ALIASES["duration"] uses the original precedence; zero is a published
    # value, not a missing value, and must not be replaced by another alias.
    aliases=f._ALIASES['duration']
    raw={aliases[0]:0,aliases[1]:7,'source':'IOL_REST','source_at':AT.isoformat(),
         'received_at':AT.isoformat(),'state':'READY'}
    result=f._field('duration',f._FieldRows([raw]),at=AT,numeric=True)
    assert result['value']==0
