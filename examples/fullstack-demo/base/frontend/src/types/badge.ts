export const MAX_BADGE_LENGTH = 32;

export interface BadgePayload {
  label: string;
  maxLength: typeof MAX_BADGE_LENGTH;
}
