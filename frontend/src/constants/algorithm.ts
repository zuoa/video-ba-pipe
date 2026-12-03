export function getDefaultAlgorithmLabel(algorithmType?: string): string {
  if (algorithmType === 'vl') return 'VL Result';
  if (algorithmType === 'ocr') return 'OCR Text';
  return ' {class}';
}
