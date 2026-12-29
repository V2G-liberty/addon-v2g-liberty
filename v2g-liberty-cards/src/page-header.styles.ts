import { css } from 'lit';

/** The title row at the top of a page, with room for a menu at the right. */
export const pageHeaderStyles = css`
  .page-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin: 12px 0 24px 0;
  }

  .page-title {
    margin: 0 0 0 24px;
    font-size: var(--ha-card-header-font-size, 1.5rem);
    font-weight: 500;
    line-height: 1.2;
    color: var(--ha-card-header-color, var(--primary-text-color));
  }
`;
