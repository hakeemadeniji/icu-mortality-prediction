/** Clinical inputs the engine understands (mirrors api/risk.py ClinicalSnapshot). */

export type FieldKind = 'number' | 'bool' | 'select'

export interface Field {
  key: string; label: string; unit?: string; kind: FieldKind
  min?: number; max?: number; step?: number; options?: [string, string][]
}

export interface Group { title: string; fields: Field[] }

const n = (key: string, label: string, unit: string, min: number, max: number, step = 1): Field =>
  ({ key, label, unit, kind: 'number', min, max, step })
const b = (key: string, label: string): Field => ({ key, label, kind: 'bool' })

export const GROUPS: Group[] = [
  {
    title: 'Patient',
    fields: [
      n('age', 'Age', 'years', 16, 110),
      { key: 'sex', label: 'Sex', kind: 'select', options: [['', '—'], ['F', 'Female'], ['M', 'Male']] },
      { key: 'admission_type', label: 'Admission type', kind: 'select',
        options: [['', '—'], ['medical', 'Medical'], ['scheduled_surgical', 'Scheduled surgical'], ['unscheduled_surgical', 'Unscheduled surgical']] },
    ],
  },
  {
    title: 'Vital signs',
    fields: [
      n('heart_rate', 'Heart rate', 'bpm', 20, 250),
      n('resp_rate', 'Respiratory rate', '/min', 4, 70),
      n('sbp', 'Systolic BP', 'mmHg', 40, 260),
      n('dbp', 'Diastolic BP', 'mmHg', 20, 160),
      n('map', 'Mean arterial pressure', 'mmHg', 25, 200),
      n('temperature', 'Temperature', '°C', 30, 43, 0.1),
      n('spo2', 'SpO₂', '%', 50, 100),
      n('fio2', 'FiO₂', 'fraction', 0.21, 1, 0.01),
      b('on_supplemental_o2', 'On supplemental O₂'),
      n('gcs', 'Glasgow Coma Scale', '3–15', 3, 15),
      { key: 'consciousness', label: 'ACVPU', kind: 'select',
        options: [['', '—'], ['A', 'Alert'], ['C', 'New confusion'], ['V', 'Voice'], ['P', 'Pain'], ['U', 'Unresponsive']] },
      b('confusion', 'New confusion'),
    ],
  },
  {
    title: 'Laboratory',
    fields: [
      n('lactate', 'Lactate', 'mmol/L', 0.2, 30, 0.1),
      n('creatinine', 'Creatinine', 'mg/dL', 0.1, 20, 0.01),
      n('baseline_creatinine', 'Baseline creatinine', 'mg/dL', 0.1, 20, 0.01),
      n('bun', 'Urea nitrogen (BUN)', 'mg/dL', 1, 250),
      n('bilirubin', 'Bilirubin', 'mg/dL', 0.1, 50, 0.1),
      n('platelets', 'Platelets', '×10³/µL', 1, 1500),
      n('wbc', 'White cells', '×10³/µL', 0.1, 200, 0.1),
      n('pao2', 'PaO₂', 'mmHg', 20, 600),
      n('paco2', 'PaCO₂', 'mmHg', 10, 150),
      n('arterial_ph', 'Arterial pH', '', 6.6, 7.8, 0.01),
      n('sodium', 'Sodium', 'mmol/L', 100, 190),
      n('potassium', 'Potassium', 'mmol/L', 1.5, 10, 0.1),
      n('bicarbonate', 'Bicarbonate', 'mmol/L', 2, 60),
      n('hematocrit', 'Haematocrit', '%', 10, 70),
      n('urine_output_ml', 'Urine output', 'mL/24 h', 0, 10000, 10),
    ],
  },
  {
    title: 'Support and history',
    fields: [
      b('mechanical_ventilation', 'Mechanical ventilation'),
      b('vasopressors', 'Vasopressors'),
      b('suspected_infection', 'Suspected infection'),
      b('postop_elective', 'Elective post-operative'),
      b('metastatic_cancer', 'Metastatic cancer'),
      b('hematologic_malignancy', 'Haematological malignancy'),
      b('aids', 'AIDS'),
      b('severe_comorbidity', 'Severe organ insufficiency / immunocompromise'),
    ],
  },
]

export const FIELD: Record<string, Field> = Object.fromEntries(GROUPS.flatMap(g => g.fields.map(f => [f.key, f])))

export const EXAMPLE: Record<string, number | boolean | string> = {
  age: 71, sex: 'M', admission_type: 'medical',
  heart_rate: 118, resp_rate: 26, sbp: 92, dbp: 54, temperature: 38.7, spo2: 92, fio2: 0.35,
  on_supplemental_o2: true, gcs: 14,
  lactate: 3.4, creatinine: 2.1, baseline_creatinine: 1.0, bun: 38, bilirubin: 1.4, platelets: 118, wbc: 17.2,
  pao2: 72, arterial_ph: 7.31, sodium: 136, potassium: 4.6, bicarbonate: 19, hematocrit: 34,
  suspected_infection: true,
}
