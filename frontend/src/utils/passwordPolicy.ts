export const PASSWORD_MIN_LENGTH = 8;
export const PASSWORD_MAX_LENGTH = 64;
export const PASSWORD_MIN_CATEGORIES = 3;

const COMMON_WEAK_PASSWORDS = new Set([
  'admin',
  'admin123',
  'admin1234',
  'admin12345',
  'admin@123',
  'admin@1234',
  'admin#123',
  'admin!123',
  'administrator',
  'root123',
  'root1234',
  'root@123',
  'root@1234',
  'password',
  'password1',
  'password12',
  'password123',
  'password@123',
  'passw0rd',
  'p@ssword',
  'p@ssw0rd',
  'p@ssw0rd1',
  'qwerty',
  'qwerty123',
  'qwerty1234',
  'qwertyuiop',
  '12345678',
  '123456789',
  '1234567890',
  '87654321',
  '987654321',
  '00000000',
  '11111111',
  '88888888',
  'abc12345',
  'abc123456',
  'abcd1234',
  'abcd@1234',
  'a1b2c3d4',
  '1q2w3e4r',
  '1q2w3e4r5t',
  '1qaz2wsx',
  '1qaz@wsx',
  'qazwsxedc',
  'zxcvbnm1',
  'zxcvbnm123',
  'welcome1',
  'welcome123',
  'welcome@123',
  'changeme',
  'changeme1',
  'changeme123',
  'letmein1',
  'letmein123',
  'iloveyou',
  'iloveyou1',
  'test1234',
  'test@123',
  'test@1234',
  'user1234',
  'user@123',
  'guest123',
  'guest1234',
  'video123',
  'video1234',
  'videoba123',
  'maquan123',
  'maquan@123',
  'default123',
  'system123',
  'operator123',
]);

const LEET_MAP: Record<string, string> = {
  '@': 'a',
  '4': 'a',
  '0': 'o',
  '1': 'i',
  '!': 'i',
  '3': 'e',
  '$': 's',
  '5': 's',
  '7': 't',
};

const KEYBOARD_ROWS = [
  'qwertyuiop',
  'asdfghjkl',
  'zxcvbnm',
  '1qaz2wsx3edc4rfv5tgb6yhn7ujm',
  '0p;/9ol.8ik,7ujm',
];

export type PasswordStrengthLevel = 'empty' | 'weak' | 'medium' | 'strong';

export interface PasswordStrengthRules {
  length: boolean;
  complexity: boolean;
  noWhitespace: boolean;
  notUsername: boolean;
  notCommonWeak: boolean;
  noWeakPattern: boolean;
  notSameAsCurrent: boolean;
}

export interface PasswordStrengthEvaluation {
  valid: boolean;
  score: number;
  level: PasswordStrengthLevel;
  rules: PasswordStrengthRules;
  errorCodes: string[];
  firstErrorCode: string | null;
}

function hasRepeatedRun(password: string, runLength = 4): boolean {
  if (password.length < runLength) return false;
  let count = 1;
  for (let i = 1; i < password.length; i += 1) {
    if (password[i].toLowerCase() === password[i - 1].toLowerCase()) {
      count += 1;
      if (count >= runLength) return true;
    } else {
      count = 1;
    }
  }
  return false;
}

function hasSequentialRun(password: string, runLength = 4): boolean {
  const lowered = password.toLowerCase();
  if (lowered.length < runLength) return false;

  for (let i = 0; i <= lowered.length - runLength; i += 1) {
    const segment = lowered.slice(i, i + runLength);
    if (/^\d+$/.test(segment) || /^[a-z]+$/.test(segment)) {
      let asc = true;
      let desc = true;
      for (let j = 0; j < runLength - 1; j += 1) {
        const diff = segment.charCodeAt(j + 1) - segment.charCodeAt(j);
        if (diff !== 1) asc = false;
        if (diff !== -1) desc = false;
      }
      if (asc || desc) return true;
    }
  }

  for (const row of KEYBOARD_ROWS) {
    const reversed = row.split('').reverse().join('');
    for (let i = 0; i <= lowered.length - runLength; i += 1) {
      const segment = lowered.slice(i, i + runLength);
      if (row.includes(segment) || reversed.includes(segment)) {
        return true;
      }
    }
  }

  return false;
}

function isCommonWeakPassword(password: string): boolean {
  const lowered = password.toLowerCase();
  if (COMMON_WEAK_PASSWORDS.has(lowered)) return true;

  const strippedEdges = lowered.replace(/^[^a-z0-9]+|[^a-z0-9]+$/g, '');
  if (COMMON_WEAK_PASSWORDS.has(strippedEdges)) return true;

  const leetNormalized = lowered
    .split('')
    .map((ch) => LEET_MAP[ch] ?? ch)
    .join('');
  return COMMON_WEAK_PASSWORDS.has(leetNormalized);
}

export function evaluatePasswordStrength(
  password: string,
  options?: {
    username?: string;
    currentPassword?: string;
  },
): PasswordStrengthEvaluation {
  if (!password) {
    return {
      valid: false,
      score: 0,
      level: 'empty',
      rules: {
        length: false,
        complexity: false,
        noWhitespace: true,
        notUsername: true,
        notCommonWeak: true,
        noWeakPattern: true,
        notSameAsCurrent: true,
      },
      errorCodes: ['PASSWORD_REQUIRED'],
      firstErrorCode: 'PASSWORD_REQUIRED',
    };
  }

  const lengthOk = password.length >= PASSWORD_MIN_LENGTH && password.length <= PASSWORD_MAX_LENGTH;
  const noWhitespace = !/[\s\x00-\x1f\x7f]/.test(password);

  const hasUpper = /[A-Z]/.test(password);
  const hasLower = /[a-z]/.test(password);
  const hasDigit = /\d/.test(password);
  const hasSpecial = /[^A-Za-z0-9\s]/.test(password);
  const categories = Number(hasUpper) + Number(hasLower) + Number(hasDigit) + Number(hasSpecial);
  const complexityOk = categories >= PASSWORD_MIN_CATEGORIES;

  const normalizedUser = (options?.username || '').trim().toLowerCase();
  let notUsername = true;
  if (normalizedUser.length >= 3) {
    const lowered = password.toLowerCase();
    const reversedUser = normalizedUser.split('').reverse().join('');
    if (lowered.includes(normalizedUser) || lowered.includes(reversedUser)) {
      notUsername = false;
    }
  }

  const notSameAsCurrent =
    options?.currentPassword === undefined ||
    options.currentPassword === '' ||
    password !== options.currentPassword;

  const notCommonWeak = !isCommonWeakPassword(password);
  const hasRepeated = hasRepeatedRun(password);
  const hasSequential = hasSequentialRun(password);
  const noWeakPattern = !hasRepeated && !hasSequential;

  const errorCodes: string[] = [];
  if (password.length < PASSWORD_MIN_LENGTH) errorCodes.push('PASSWORD_TOO_SHORT');
  if (password.length > PASSWORD_MAX_LENGTH) errorCodes.push('PASSWORD_TOO_LONG');
  if (!noWhitespace) errorCodes.push('PASSWORD_CONTAINS_WHITESPACE');
  if (!complexityOk) errorCodes.push('PASSWORD_COMPLEXITY');
  if (!notUsername) errorCodes.push('PASSWORD_CONTAINS_USERNAME');
  if (!notSameAsCurrent) errorCodes.push('PASSWORD_SAME_AS_CURRENT');
  if (!notCommonWeak) errorCodes.push('PASSWORD_COMMON_WEAK');
  if (hasRepeated) errorCodes.push('PASSWORD_REPEATED_CHARS');
  if (hasSequential) errorCodes.push('PASSWORD_SEQUENTIAL_PATTERN');

  let score = 0;
  if (password.length >= PASSWORD_MIN_LENGTH) score += 1;
  if (complexityOk) score += 1;
  if (password.length >= 12 && categories >= 3) score += 1;
  if (categories === 4 && password.length >= 10) score += 1;
  if (errorCodes.length > 0) {
    score = Math.min(score, 1);
  }

  const valid = errorCodes.length === 0;
  const level: PasswordStrengthLevel =
    valid && score >= 3 ? 'strong' : valid && score >= 2 ? 'medium' : 'weak';

  return {
    valid,
    score,
    level,
    rules: {
      length: lengthOk,
      complexity: complexityOk,
      noWhitespace,
      notUsername,
      notCommonWeak,
      noWeakPattern,
      notSameAsCurrent,
    },
    errorCodes,
    firstErrorCode: errorCodes[0] ?? null,
  };
}

export function passwordErrorMessageKey(code?: string | null): string {
  switch (code) {
    case 'PASSWORD_REQUIRED':
      return 'password.err.required';
    case 'PASSWORD_TOO_SHORT':
      return 'password.err.tooShort';
    case 'PASSWORD_TOO_LONG':
      return 'password.err.tooLong';
    case 'PASSWORD_CONTAINS_WHITESPACE':
      return 'password.err.whitespace';
    case 'PASSWORD_COMPLEXITY':
      return 'password.err.complexity';
    case 'PASSWORD_CONTAINS_USERNAME':
      return 'password.err.containsUsername';
    case 'PASSWORD_SAME_AS_CURRENT':
      return 'password.err.sameAsCurrent';
    case 'PASSWORD_COMMON_WEAK':
      return 'password.err.commonWeak';
    case 'PASSWORD_REPEATED_CHARS':
      return 'password.err.repeatedChars';
    case 'PASSWORD_SEQUENTIAL_PATTERN':
      return 'password.err.sequentialPattern';
    case 'INVALID_CURRENT_PASSWORD':
      return 'password.err.invalidCurrent';
    case 'PASSWORD_CONFIRM_MISMATCH':
      return 'password.err.confirmMismatch';
    default:
      return 'password.err.weakGeneric';
  }
}
