from app.processors import normid, normname, match, process_one
from PIL import Image

def test_identifier_and_name_normalization():
    assert normid('1234-5678 9012') == '123456789012'
    assert normname('RAVI KUMAR') == normname('Kumar, Ravi')

def test_match_statuses():
    rows=[{'identifier':'123456789012','name':'Ravi Kumar','amount':1200.00}]
    assert match('123456789012','Kumar Ravi',1200.50,rows)['status']=='Matched'
    assert match('123456789012','Amit Sharma',1200,rows)['status']=='Name mismatch'
    assert match('123456789012','Ravi Kumar',1250,rows)['status']=='Amount mismatch'
    assert match('999999999999','Ravi Kumar',1200,rows)['status']=='Missing'

def test_blank_identifier_is_missing():
    assert match('', 'Ravi Kumar', 100, [])['status']=='Missing'

def test_blank_image_is_flagged(tmp_path):
    p=tmp_path/'blank.png'; Image.new('RGB',(800,600),'white').save(p)
    result=process_one(p)
    assert result['status'] in {'REVIEW_REQUIRED','FAILED'}
