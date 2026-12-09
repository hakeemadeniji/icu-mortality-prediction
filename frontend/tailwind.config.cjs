/** Clinical light theme. Status colours follow the reserved status palette and always
 *  ship with an icon and a text label, never colour alone. */
module.exports = {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        ink: { DEFAULT: '#191919', 2: '#5c5c5c', 3: '#8a8a8a' },
        line: { DEFAULT: '#e3e5e8', strong: '#cfd3d8' },
        canvas: '#f5f6f8',
        brand: { DEFAULT: '#1b64be', dark: '#0f4a96', tint: '#e8f1fc' },
        tier: { emergency: '#dc3c3d', urgent: '#f18a59', watch: '#fbb315', none: '#9aa1a9' },
        series: { blue: '#257de0', red: '#ec4647', track: '#cce3fd' },
      },
      fontFamily: {
        // system stack: hospital networks commonly block third-party font CDNs
        sans: ['"Segoe UI"', 'system-ui', '-apple-system', 'Roboto', '"Helvetica Neue"', 'Arial', 'sans-serif'],
        mono: ['"Cascadia Mono"', 'Consolas', '"SFMono-Regular"', 'Menlo', 'monospace'],
      },
    },
  },
  plugins: [],
}
