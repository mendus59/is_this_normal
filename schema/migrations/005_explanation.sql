-- The analysis section explaining each item's rating is stored as analysis rows of kind 'explanation'.
ALTER TABLE analysis DROP CONSTRAINT IF EXISTS analysis_kind_check;
ALTER TABLE analysis ADD CONSTRAINT analysis_kind_check CHECK (kind IN (
    'summary', 'citation_check', 'authority_digest', 'analog_assessment', 'type_assessment',
    'score', 'verification', 'citation_use', 'overview', 'explanation'));
