// Positive flower recognition for Perception, not a walking-clearance policy.
const benignSmallFlowers = new Set([
  'dandelion', 'poppy', 'blue_orchid', 'allium', 'azure_bluet', 'oxeye_daisy',
  'cornflower', 'lily_of_the_valley', 'red_tulip', 'orange_tulip', 'white_tulip', 'pink_tulip'
])
export const isBenignSmallFlower = name => benignSmallFlowers.has(name)
