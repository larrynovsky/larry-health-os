from datetime import date
import pytest
from autosleep_analysis import evidence_id,extract_sleep_section,validate_record,START,END

def test_section_is_part_of_report_and_extracted_without_markup():
 text='До. '+START+'Синтетический вывод о сне.'+END+' После.'
 report,analysis=extract_sleep_section(text)
 assert report=='До. Синтетический вывод о сне. После.'
 assert analysis=='Синтетический вывод о сне.'

@pytest.mark.parametrize('text',['Нет раздела',START+'Незавершённый',END+'Неверный'+START,START+'x'*2001+END,START+'a'+END+START+'b'+END])
def test_invalid_section_is_not_promoted_to_assessment(text):
 cleaned,analysis=extract_sleep_section(text)
 assert analysis is None and START not in cleaned and END not in cleaned

def test_evidence_revision_and_hrv_revision_change_fingerprint():
 basis={'day':'2026-02-12','source':'AutoSleepDirect','snapshot_id':'a'*64,'hrv':None}
 a=evidence_id(basis)
 assert len(a)==64 and a==evidence_id(dict(basis))
 assert a!=evidence_id(dict(basis,hrv={'avg':44}))
 assert a!=evidence_id(dict(basis,snapshot_id='b'*64))

@pytest.mark.parametrize('stamp',['2026-02-12T10:00:00','invalid'])
def test_analysis_needs_explicit_generation_timezone(stamp):
 with pytest.raises(ValueError):validate_record('2026-02-12','a'*64,'Synthetic',stamp)
