export function imageUrl(url, size = 'w342') {
  if (typeof url !== 'string') return ''
  const match = url.match(/^https:\/\/image\.tmdb\.org\/t\/p\/(?:w342|w500|w780|w1280|original)(\/[A-Za-z0-9/_-]+\.(?:jpg|jpeg|png|webp))$/i)
  if (!match) return ''
  const imageSize = size === 'w1280' ? 'w1280' : 'w342'
  return `https://image.tmdb.org/t/p/${imageSize}${match[1]}`
}
