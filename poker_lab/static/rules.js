'use strict';
/* Quick rules boxes for the Hand library: a native <details> pill per game that opens a short
   reminder of how the game works. Built with DOM calls and textContent only. */
window.GAME_RULES = {
  nlhe: {
    short: "Hold'em",
    uses: 'any five of your two cards and the board',
    rules: [
      'Two hole cards each, five shared board cards.',
      'Betting before the flop, on the flop, the turn and the river.',
      'No-limit: you can bet any amount up to your whole stack.',
      'Best five-card hand wins the pot.',
    ],
  },
  sd: {
    short: 'Short Deck',
    uses: 'any five of your two cards and the board, from a 36-card deck (the twos to fives are removed)',
    rules: [
      'The deck has 36 cards: the twos, threes, fours and fives are taken out, so sixes are the lowest cards. Two hole cards each, five shared board cards, no-limit.',
      'There is no small or big blind. Everyone puts in an ante, and the button also posts a blind (its own chips, the first bet to call). The betting rounds are Hold\'em\'s. With only two players, PokerKit puts the blind on the player who acts last before the flop.',
      'Ranking, as PokerKit implements it: a flush beats a full house. A straight beats three of a kind, as in Hold\'em. A-6-7-8-9 is the lowest straight, and 10-J-Q-K-A the highest.',
      'Rooms differ: some rank three of a kind above a straight, and some keep the full house above the flush. This site follows PokerKit\'s ranking, so check the house rules before you play elsewhere.',
      'Every number shown for this game is for 36 cards. Charts, quizzes and other tools built for the 52-card game are not offered.',
    ],
    example: 'You hold A♠ 6♥ and the board is 7♦ 8♣ 9♠ K♥ Q♠. A-6-7-8-9 is a straight to the nine, the lowest straight; any other straight beats it.',
  },
  plo: {
    short: 'PLO',
    uses: 'exactly two of your four cards plus exactly three from the board',
    rules: [
      'Four hole cards each, five shared board cards.',
      'You must use exactly two hole cards. Four spades on the board is not a flush unless you hold two spades.',
      'Pot-limit: the biggest raise is the size of the pot after you call.',
      'Best five-card hand wins the pot.',
    ],
  },
  plo5: {
    short: 'PLO5',
    uses: 'exactly two of your five cards plus exactly three from the board',
    rules: [
      'Same as PLO, but five hole cards each.',
      'More cards means stronger hands: expect straights and flushes to be beaten more often.',
      'Pot-limit betting.',
    ],
  },
  plo6: {
    short: 'PLO6',
    uses: 'exactly two of your six cards plus exactly three from the board',
    rules: [
      'Same as PLO, but six hole cards each.',
      'Six cards make fifteen two-card combinations, so the nuts turn up often.',
      'Pot-limit betting.',
    ],
  },
  cour: {
    short: 'Courchevel',
    uses: 'exactly two of your five cards plus exactly three from the board',
    rules: [
      'Five hole cards each, five shared board cards, pot-limit, with Omaha\'s blinds and betting.',
      'The first flop card (the door card) is dealt face up before the first betting round, so everyone bets with it showing. After that round the other two flop cards come, then the turn and the river.',
      'You must use exactly two hole cards and exactly three board cards, as in Omaha. Four spades on the board is not a flush unless you hold two spades.',
      'Best five-card hand wins the pot.',
    ],
    example: 'The door card is the 9♠. You hold A♠ K♠ 7♦ 7♣ 2♥ and bet knowing the nine is out there. If the flop finishes 9♠ 5♠ 3♠, your two spades with those three make an ace-high flush.',
  },
  cour8: {
    short: 'Courchevel Hi-Lo',
    uses: 'exactly two of your five cards plus exactly three from the board, chosen separately for high and for low',
    rules: [
      'Five hole cards each, five shared board cards, pot-limit, with Omaha\'s blinds and betting.',
      'The first flop card (the door card) is dealt face up before the first betting round, so everyone bets with it showing. After that round the other two flop cards come, then the turn and the river.',
      'The pot is split: half to the best high hand, half to the best low hand. For each half you must use exactly two hole cards and exactly three board cards, and the two halves may use different cards.',
      'A low is five different cards eight or lower. Aces count low, straights and flushes do not hurt a low. Best low is A-2-3-4-5.',
      'If nobody has a qualifying low, the high hand takes the whole pot. Winning both halves is a scoop. If two hands tie for a half they share it; an odd chip goes the way the engine\'s rule sends it.',
    ],
    example: 'The door card is the 2♠ and the board ends 2♠ 5♦ 7♣ K♥ 9♦. You hold K♠ K♦ 4♣ 6♥ J♣: three kings make the best high hand, and 4-6 with 2-5-7 is a 7-6-5-4-2 low. Your opponent holds A♣ 3♦ Q♦ J♠ 8♣: the A and 3 with 2-5-7 make the better low, 7-5-3-2-A. You win the high half and your opponent the low half, so the pot is split.',
  },
  plo8: {
    short: 'PLO8',
    uses: 'two hole cards plus three board cards, chosen separately for high and for low',
    rules: [
      'Four hole cards each, Omaha rules, pot-limit.',
      'The pot is split: half to the best high hand, half to the best low hand.',
      'A low is five different cards eight or lower. Aces count low, straights and flushes do not hurt a low. Best low is A-2-3-4-5.',
      'If nobody has a qualifying low, the high hand takes the whole pot.',
      'Winning both halves is a scoop.',
    ],
  },
  lhe: {
    short: 'Limit Hold\'em',
    uses: 'any five of your two cards and the board',
    rules: [
      'Two hole cards each and five shared board cards, like Hold\'em, but fixed limit: every bet and raise is one set size.',
      'The size is the small bet (the big blind) before the flop and on the flop, and the big bet (double) on the turn and river.',
      'A round allows four bets or raises (PokerKit does not count the big blind as a bet, so before the flop that is four raises after the blinds). When the cap is reached you can only call or fold.',
      'Best five-card hand wins the pot.',
    ],
    example: 'With blinds 1 and 2 the bets are 2 before the turn and 4 on the turn and river. Raising before the flop always makes it 4 to go, then 6, 8 and 10.',
  },
  lo8: {
    short: 'Limit Omaha Hi-Lo',
    uses: 'two hole cards plus three board cards, chosen separately for high and for low',
    rules: [
      'Four hole cards each and five board cards, Omaha rules, fixed limit: small bet before the turn, big bet (double) on the turn and river, four bets or raises a round.',
      'The pot is split: half to the best high hand, half to the best low hand (five different cards eight or lower, aces low).',
      'If nobody has a qualifying low, the high hand takes the whole pot. Winning both halves is a scoop.',
      'PokerKit\'s own class of this name is pot-limit with no raise cap, so the game here is built from its generic state with Limit Hold\'em\'s streets.',
    ],
    example: 'A♠ 2♦ K♣ Q♥ with a board of 3♣ 5♦ 9♠ 8♥ J♣ makes the low 8-5-3-2-A (the A and 2 from your hand, 3-5-8 from the board), and your best high hand is only king-high.',
  },
  td27: {
    short: '2-7 Triple Draw',
    uses: 'all five cards as a deuce-to-seven low (aces high, straights and flushes count against you)',
    rules: [
      'Five cards each, blinds, three draws and four fixed-limit betting rounds (small bets first, big bets in the last two).',
      'In each draw you may throw away any of your cards, or none (stand pat), and receive the same number back.',
      'The lowest hand wins. Aces are always high, and straights and flushes count against you, so 7-5-4-3-2 is the best possible hand.',
      'Equal hands split the pot.',
    ],
    reading: 'Lows are named by their highest card: 9-6-5-3-2 is a nine low, a good hand, because only a seven low, an eight low or a lower nine low beats it. The best possible hand is 7-5-4-3-2; aces are high, and straights and flushes count against you.',
    example: '7♠ 5♦ 4♣ 3♥ 2♠ has a flush-free, straight-free seven low: the best hand. 6♠ 5♦ 4♣ 3♥ 2♠ is a straight, so it is worse than a king-high hand.',
  },
  dramaha: {
    short: 'Dramaha',
    uses: 'board half, exactly two hole cards plus three board cards; draw half, your five hole cards only',
    rules: [
      'Five hole cards each and a five-card board, pot-limit.',
      'After the flop betting, each player may discard any number of cards and draw replacements, once.',
      'The pot is split: half to the best Omaha hand using the board, half to the best five-card hand in your hole.',
      'Winning both halves is a scoop.',
    ],
  },
  pine: {
    short: 'Pineapple',
    uses: 'any five of your two kept cards and the board (the best two of your three cards, chosen by you before the flop)',
    rules: [
      'Three hole cards each, five shared board cards, no-limit, with Hold\'em\'s blinds and betting rounds.',
      'After the pre-flop betting ends, and before the flop, every player who is still in discards one hole card. You must discard one: you cannot keep all three, and nothing is dealt back.',
      'From the flop on it is Hold\'em with the two cards you kept. The best five-card hand wins the pot.',
      'Discard timing: some rooms have the discard before the pre-flop betting. This site uses after the pre-flop betting, so everyone has bet with three cards and discards with the flop still to come. House rules differ, so check the rules before you play elsewhere.',
      'The built-in bots follow a simple rule of thumb for the discard (the higher pre-flop point count of the two cards kept). It is not a strategy claim.',
    ],
    example: 'You hold A♠ K♠ 7♦ and discard the 7♦ before the flop. You play on with A♠ K♠.',
  },
  cpine: {
    short: 'Crazy Pineapple',
    uses: 'any five of your two kept cards and the board (the best two of your three cards, chosen by you after the flop)',
    rules: [
      'Three hole cards each, five shared board cards, no-limit, with Hold\'em\'s blinds and betting rounds.',
      'You play the pre-flop and the flop betting with all three cards. After the flop betting ends, and before the turn, every player who is still in discards one hole card. You must discard one, and nothing is dealt back.',
      'From the turn on it is Hold\'em with the two cards you kept. The best five-card hand wins the pot.',
      'Discard timing: this site has the discard after the flop betting, the usual Crazy Pineapple rule. House rules differ, so check the rules before you play elsewhere.',
      'The built-in bots follow a simple rule of thumb: keep the two cards that make the best hand with the flop, then the best draw. It is not a strategy claim.',
    ],
    example: 'You hold 9♥ 8♥ K♣ on a flop of 7♥ 6♥ 2♠ and discard the K♣, keeping the open-ended straight and flush draw.',
  },
  lpine: {
    short: 'Lazy Pineapple',
    uses: 'at most two of your three hole cards (none, one or two) with the board; never all three',
    rules: [
      'Three hole cards each, five shared board cards, no-limit. Nobody discards, so you keep all three cards to the showdown.',
      'At the showdown you may use at most two of your hole cards with the board. A flush that needs three of your hole cards does not count.',
      'You do not choose which two: the best five-card hand you can make with no more than two hole cards is used for you.',
      'The best five-card hand wins the pot. It is also called Tahoe.',
    ],
    example: 'You hold A♠ K♠ Q♠ and the board is 2♠ 7♠ 9♦ 3♣ 4♥. Three spades from your hand make a flush only if all three count, so it does not: you have ace-high.',
  },
  fpine: {
    short: 'Limit Pineapple',
    uses: 'any five of your two kept cards and the board (the best two of your three cards, chosen by you before the flop)',
    rules: [
      'Three hole cards each, five shared board cards, fixed-limit, with Hold\'em\'s blinds and betting rounds.',
      'Fixed-limit betting: every bet and raise is one set size, the small bet (one big blind) before the turn and the big bet (double) on the turn and river, with at most four bets or raises a round.',
      'After the pre-flop betting ends, and before the flop, every player who is still in discards one hole card. You must discard one: you cannot keep all three, and nothing is dealt back.',
      'From the flop on it is Hold\'em with the two cards you kept. The best five-card hand wins the pot.',
      'Discard timing: some rooms have the discard before the pre-flop betting. This site uses after the pre-flop betting, so everyone has bet with three cards and discards with the flop still to come. House rules differ, so check the rules before you play elsewhere.',
      'The built-in bots follow a simple rule of thumb for the discard (the higher pre-flop point count of the two cards kept). It is not a strategy claim.',
    ],
    example: 'You hold A♠ K♠ 7♦ and discard the 7♦ before the flop. You play on with A♠ K♠.',
  },
  fcpine: {
    short: 'Limit Crazy Pineapple',
    uses: 'any five of your two kept cards and the board (the best two of your three cards, chosen by you after the flop)',
    rules: [
      'Three hole cards each, five shared board cards, fixed-limit, with Hold\'em\'s blinds and betting rounds.',
      'Fixed-limit betting: every bet and raise is one set size, the small bet (one big blind) before the turn and the big bet (double) on the turn and river, with at most four bets or raises a round.',
      'You play the pre-flop and the flop betting with all three cards. After the flop betting ends, and before the turn, every player who is still in discards one hole card. You must discard one, and nothing is dealt back.',
      'From the turn on it is Hold\'em with the two cards you kept. The best five-card hand wins the pot.',
      'Discard timing: this site has the discard after the flop betting, the usual Crazy Pineapple rule. House rules differ, so check the rules before you play elsewhere.',
      'The built-in bots follow a simple rule of thumb: keep the two cards that make the best hand with the flop, then the best draw. It is not a strategy claim.',
    ],
    example: 'You hold 9♥ 8♥ K♣ on a flop of 7♥ 6♥ 2♠ and discard the K♣, keeping the open-ended straight and flush draw.',
  },
  flpine: {
    short: 'Limit Lazy Pineapple',
    uses: 'at most two of your three hole cards (none, one or two) with the board; never all three',
    rules: [
      'Three hole cards each, five shared board cards, fixed-limit. Nobody discards, so you keep all three cards to the showdown.',
      'Fixed-limit betting: every bet and raise is one set size, the small bet (one big blind) before the turn and the big bet (double) on the turn and river, with at most four bets or raises a round.',
      'At the showdown you may use at most two of your hole cards with the board. A flush that needs three of your hole cards does not count.',
      'You do not choose which two: the best five-card hand you can make with no more than two hole cards is used for you.',
      'The best five-card hand wins the pot. It is also called Tahoe.',
    ],
    example: 'You hold A♠ K♠ Q♠ and the board is 2♠ 7♠ 9♦ 3♣ 4♥. Three spades from your hand make a flush only if all three count, so it does not: you have ace-high.',
  },
  ppine: {
    short: 'Pot-limit Pineapple',
    uses: 'any five of your two kept cards and the board (the best two of your three cards, chosen by you before the flop)',
    rules: [
      'Three hole cards each, five shared board cards, pot-limit, with Hold\'em\'s blinds and betting rounds.',
      'Pot-limit betting: a bet or raise may be any amount up to the size of the pot.',
      'After the pre-flop betting ends, and before the flop, every player who is still in discards one hole card. You must discard one: you cannot keep all three, and nothing is dealt back.',
      'From the flop on it is Hold\'em with the two cards you kept. The best five-card hand wins the pot.',
      'Discard timing: some rooms have the discard before the pre-flop betting. This site uses after the pre-flop betting, so everyone has bet with three cards and discards with the flop still to come. House rules differ, so check the rules before you play elsewhere.',
      'The built-in bots follow a simple rule of thumb for the discard (the higher pre-flop point count of the two cards kept). It is not a strategy claim.',
    ],
    example: 'You hold A♠ K♠ 7♦ and discard the 7♦ before the flop. You play on with A♠ K♠.',
  },
  pcpine: {
    short: 'Pot-limit Crazy Pineapple',
    uses: 'any five of your two kept cards and the board (the best two of your three cards, chosen by you after the flop)',
    rules: [
      'Three hole cards each, five shared board cards, pot-limit, with Hold\'em\'s blinds and betting rounds.',
      'Pot-limit betting: a bet or raise may be any amount up to the size of the pot.',
      'You play the pre-flop and the flop betting with all three cards. After the flop betting ends, and before the turn, every player who is still in discards one hole card. You must discard one, and nothing is dealt back.',
      'From the turn on it is Hold\'em with the two cards you kept. The best five-card hand wins the pot.',
      'Discard timing: this site has the discard after the flop betting, the usual Crazy Pineapple rule. House rules differ, so check the rules before you play elsewhere.',
      'The built-in bots follow a simple rule of thumb: keep the two cards that make the best hand with the flop, then the best draw. It is not a strategy claim.',
    ],
    example: 'You hold 9♥ 8♥ K♣ on a flop of 7♥ 6♥ 2♠ and discard the K♣, keeping the open-ended straight and flush draw.',
  },
  plpine: {
    short: 'Pot-limit Lazy Pineapple',
    uses: 'at most two of your three hole cards (none, one or two) with the board; never all three',
    rules: [
      'Three hole cards each, five shared board cards, pot-limit. Nobody discards, so you keep all three cards to the showdown.',
      'Pot-limit betting: a bet or raise may be any amount up to the size of the pot.',
      'At the showdown you may use at most two of your hole cards with the board. A flush that needs three of your hole cards does not count.',
      'You do not choose which two: the best five-card hand you can make with no more than two hole cards is used for you.',
      'The best five-card hand wins the pot. It is also called Tahoe.',
    ],
    example: 'You hold A♠ K♠ Q♠ and the board is 2♠ 7♠ 9♦ 3♣ 4♥. Three spades from your hand make a flush only if all three count, so it does not: you have ace-high.',
  },
  kuhn: {
    short: 'Kuhn',
    uses: 'your one card',
    rules: [
      'Three cards in the deck: J, Q and K. One card each, ante 1.',
      'One betting round with a single bet of 1: check or bet, then call or fold.',
      'Highest card wins at showdown.',
      'Small enough to solve exactly; play it against a policy you solved on the Learn tab.',
    ],
  },
  leduc: {
    short: 'Leduc',
    uses: 'your one card, paired with the board card if it matches',
    rules: [
      'Six cards: J, Q and K in two suits. One card each, ante 1.',
      'Two betting rounds: bets of 2, then 4, with one bet and one raise allowed per round.',
      'One board card is revealed between the rounds.',
      'A pair with the board wins; otherwise the higher card wins.',
    ],
  },
  bigo: {
    short: 'Big O',
    uses: 'two hole cards plus three board cards, chosen separately for high and for low',
    rules: [
      'PLO8 with five hole cards each.',
      'Pot split between the best high hand and the best eight-or-better low.',
      'No qualifying low means the high hand takes it all.',
    ],
  },
  stud: {
    short: 'Stud',
    uses: 'the best five of your seven cards (two down, four up, one down)',
    rules: [
      'Seven cards each, no board: two face down and one face up on 3rd street, then one face up on each of 4th, 5th and 6th street, and the last one face down on 7th.',
      'Everyone antes. The lowest up card must bring it in (a small forced bet) and may instead complete it to the small bet. Equal ranks: the suit decides, clubs lowest, then diamonds, hearts, spades.',
      'After 3rd street the best up hand acts first. Fixed limit: the small bet on 3rd and 4th street, the big bet (double) on 5th, 6th and 7th; a bet and three raises at most per round.',
      'The best five-card high hand wins the pot.',
    ],
    example: 'A♠ A♦ K♣ K♦ 7♥ 2♣ 3♦ is two pair, aces and kings with a seven, and beats any single pair.',
  },
  stud8: {
    short: 'Stud Hi-Lo',
    uses: 'the best five of your seven cards for high, and separately the best five different cards eight or lower for low',
    rules: [
      'Seven-card stud with the same antes, bring-in (lowest up card) and limits as Stud.',
      'The pot is split: half to the best high hand, half to the best low hand.',
      'A low is five different ranks, all eight or lower. Aces are low, straights and flushes do not hurt a low. The best low is A-2-3-4-5.',
      'If nobody has a qualifying low, the high hand takes the whole pot. Winning both halves is a scoop.',
    ],
    example: 'A♠ 2♦ 4♣ 6♥ 7♠ K♦ K♣ has a pair of kings for high and 7-6-4-2-A for low, so it is in line for both halves.',
  },
  razz: {
    short: 'Razz',
    uses: 'the lowest five of your seven cards (aces low; straights and flushes do not count against you)',
    rules: [
      'Seven-card stud played for the lowest hand, with the same deal, antes and fixed limits as Stud.',
      'The highest up card brings it in on 3rd street (equal ranks: the suit decides, spades highest). After that the lowest showing hand acts first.',
      'Pairs are bad: the best hands have five different ranks. The best hand is A-2-3-4-5, the wheel.',
      'The lowest five-card hand wins the pot.',
    ],
    example: 'A♠ 2♦ 3♣ 4♥ 6♠ K♦ K♣ makes 6-4-3-2-A, a six-low. The pair of kings is just left out.',
  },
  badugi: {
    short: 'Badugi',
    uses: 'the most of your four cards that have different suits and different ranks (aces low)',
    rules: [
      'Four cards each, blinds, three draws and four fixed-limit betting rounds (small bets first, big bets at the end).',
      'In each draw you may throw away any of your cards, or none (stand pat), and receive the same number back.',
      'Your hand is the largest set of cards with no repeated suit and no repeated rank. Four cards beat three, three beat two; with the same count, lower is better. A-2-3-4 of four suits is the best hand.',
      'The best badugi wins the pot. Equal badugis split it.',
    ],
    reading: 'A badugi is the most cards you hold with all different suits and all different ranks. Four cards beat three, three beat two, and among the same number the lower cards win: A-2-3-4 of four suits is the best hand.',
    example: 'A♠ 3♦ 5♣ 9♥ is a nine-high badugi. Change the 9♥ to a 9♠ and the A♠ and 9♠ clash, so the hand is only the three cards 5-3-A.',
  },
  badacey: {
    short: 'Badacey',
    uses: 'badugi half: the most cards of different suits and ranks (aces low); low half: all five cards as an ace-to-five low',
    rules: [
      'Five cards each, blinds, three draws, fixed limit: the Badugi structure with a fifth card.',
      'The pot is split: half to the best badugi, half to the best five-card ace-to-five low (aces low, straights and flushes ignored, pairs count against you). There is no qualifier.',
      'One hand can win both halves.',
    ],
    reading: 'Read each half separately: the badugi half names the best set of cards with different suits and ranks (four cards beat three; A-2-3-4 is best), and the low half is named by its highest card (8-6-4-2-A is an eight low; 5-4-3-2-A is best).',
    example: 'A♠ 2♦ 3♣ 4♥ 5♠ is the best hand for both halves: A-2-3-4 is the best badugi and A-2-3-4-5 is the best low, so it scoops.',
  },
  badeucy: {
    short: 'Badeucy',
    uses: 'badugi half: the most cards of different suits and ranks (aces high); low half: all five cards as a deuce-to-seven low',
    rules: [
      'Five cards each, blinds, three draws, fixed limit, like Badacey but with deuce-to-seven order: aces are always high (the worst card).',
      'The pot is split: half to the best badugi, half to the best deuce-to-seven low. In the low half straights and flushes count against you, so 7-5-4-3-2 is the best possible hand and 6-5-4-3-2 is a straight.',
      'One hand can win both halves.',
    ],
    reading: 'Read each half separately: the badugi half names the best set of cards with different suits and ranks (aces high, so 2-3-4-5 is best), and the low half is a deuce-to-seven low named by its highest card (7-5-4-3-2 is best; straights and flushes count against you).',
    example: '2♠ 3♦ 4♣ 5♥ 7♠ has a five-high badugi (2-3-4-5) and the best possible low, 7-5-4-3-2, so it scoops.',
  },
};

// Returns a <details class="rules-box"> for a game key, or null if the key has no rules.
window.rulesBox = function rulesBox(key) {
  if (!Object.prototype.hasOwnProperty.call(window.GAME_RULES, key)) return null;
  const game = window.GAME_RULES[key];

  const box = document.createElement('details');
  box.className = 'rules-box';
  box.dataset.key = key;

  const summary = document.createElement('summary');
  summary.className = 'rules-pill';
  const glyph = document.createElement('span');
  glyph.className = 'rules-glyph';
  glyph.setAttribute('aria-hidden', 'true');
  glyph.textContent = 'ⓘ';
  const label = document.createElement('span');
  label.textContent = game.short;
  summary.append(glyph, label);

  const body = document.createElement('div');
  body.className = 'rules-body';
  const list = document.createElement('ul');
  for (const line of game.rules) {
    const item = document.createElement('li');
    item.textContent = line;
    list.append(item);
  }
  const uses = document.createElement('p');
  uses.className = 'rules-uses';
  uses.textContent = `Hand uses: ${game.uses}`;
  body.append(list, uses);
  if (game.reading) {
    const reading = document.createElement('p');
    reading.className = 'rules-uses rules-reading';
    reading.textContent = `Reading your hand: ${game.reading}`;
    body.append(reading);
  }
  if (game.example) {
    const example = document.createElement('p');
    example.className = 'rules-uses rules-example';
    example.textContent = `Example: ${game.example}`;
    body.append(example);
  }

  box.append(summary, body);

  // Keep a card inside the screen: if it would overflow the right edge but fits when
  // anchored to the pill's right edge, anchor it there instead.
  box.addEventListener('toggle', () => {
    box.classList.remove('flip', 'rules-down');
    body.style.removeProperty('max-height');
    if (!box.open) return;
    const rect = box.getBoundingClientRect();
    if (box.classList.contains('rules-up')) {
      // Opens above the pill, at most 60% of the window tall, scrolling inside if needed. If there is
      // hardly any room above (a scrolled phone page), open below instead.
      const above = rect.top - 12, below = window.innerHeight - rect.bottom - 12;
      const down = above < 140 && below > above;
      box.classList.toggle('rules-down', down);
      body.style.setProperty('max-height', `${Math.max(100, Math.min(window.innerHeight * 0.6, down ? below : above))}px`);
      return;
    }
    const width = body.offsetWidth;
    if (rect.left + width > window.innerWidth - 8 && rect.right - width >= 8) box.classList.add('flip');
  });

  // A mouse that leaves the pill and its card closes the card, after a short pause so crossing the gap between them (or a brief
  // overshoot) does not. Touch and keyboard users close it as before: a tap outside, the pill again, or Escape.
  let leaving = 0;
  box.addEventListener('pointerleave', event => {
    if (event.pointerType !== 'mouse' || !box.open) return;
    clearTimeout(leaving);
    leaving = setTimeout(() => { if (!box.matches(':hover') && !box.contains(document.activeElement && document.activeElement.closest('.rules-body'))) box.open = false; }, 350);
  });
  box.addEventListener('pointerenter', () => clearTimeout(leaving));

  return box;
};

// Escape closes the open rules card and returns focus to its pill.
document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  const open = [...document.querySelectorAll('details.rules-box[open]')];
  if (!open.length) return;
  const box = open[open.length - 1];
  box.open = false;
  box.querySelector('summary').focus();
});

// Clicking or tapping anywhere outside an open rules box closes it.
document.addEventListener('click', event => {
  document.querySelectorAll('details.rules-box[open]').forEach(box => {
    if (!box.contains(event.target)) box.open = false;
  });
});
