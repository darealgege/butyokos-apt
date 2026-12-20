# BütyökOS APT

A BütyökOS nyilvános, aláírt alkalmazástárolója. A jelenlegi `butyokos-dev` csatorna választható próba Kubuntu 26.04 `amd64` rendszeren. A csatorna használatához GitHub-fiók nem kell. Az Ubuntu/Kubuntu csomagforrások és biztonsági frissítések a helyükön maradnak.

## Elérhető DEV csomagok

| Alkalmazás | APT csomagnév |
| --- | --- |
| Bütyök Companion | `butyokos-companion` |
| Bütyök Chat | `butyokos-chat-dev` |
| Bütyök Commander (C++), kétpaneles fájlkezelés | `butyokos-commander` |
| Bütyök Maps | `butyokos-maps-dev` |
| Bütyök Naptár | `butyokos-calendar-dev` |
| Bütyök Paint | `butyokos-paint-dev` |
| Bütyök TV | `butyokos-tv-dev` |

Az aktuális verziók a [csomagindexben](https://darealgege.github.io/butyokos-apt/dev/dists/butyokos-dev/main/binary-amd64/Packages), a Discoverben megjelenő nevek és kategóriák az [AppStream-indexben](https://darealgege.github.io/butyokos-apt/dev/dists/butyokos-dev/main/dep11/Components-amd64.yml) szerepelnek. Az alkalmazáson belüli szolgáltatásokhoz BütyökAI-fiók és az adott szolgáltatás engedélye szükséges lehet.

A stabil alkalmazáscsatorna külön kiadás. A BütyökOS kernel és az admin Kanban saját terítési úton érkezik. A Kanban elérését a párosított Companion-fiók jogosultsága határozza meg.

## A DEV forrás ellenőrzése és felvétele

Ha a rendszer már beállította a `butyokos-dev` forrást, használd azt a bejegyzést. Kézi felvételnél töltsd le a [DEV archívum nyilvános kulcsát](https://darealgege.github.io/butyokos-apt/dev/butyokos-dev-archive.gpg). Ellenőrizd az ujjlenyomatot az alábbi paranccsal.

```sh
gpg --show-keys --with-fingerprint ./butyokos-dev-archive.gpg
```

A DEV alkalmazástároló teljes ujjlenyomata `4D3E41686BA28B4F4C5DD4608E3FF8E926F0B620`. Egyezés esetén helyezd el a nyilvános kulcsot az APT kulcstárában.

```sh
sudo install -d -m 0755 /etc/apt/keyrings
sudo install -m 0644 ./butyokos-dev-archive.gpg /etc/apt/keyrings/butyokos-dev-archive.gpg
```

Az `/etc/apt/sources.list.d/butyokos-dev.sources` tartalma:

```deb822
Types: deb
URIs: https://darealgege.github.io/butyokos-apt/dev/
Suites: butyokos-dev
Components: main
Architectures: amd64
Signed-By: /etc/apt/keyrings/butyokos-dev-archive.gpg
```

Az `apt update` ellenőrzi az [aláírt indexet és érvényességét](https://darealgege.github.io/butyokos-apt/dev/dists/butyokos-dev/InRelease). Ezután a kiválasztott app a Discoverből vagy a fenti csomagnévvel telepíthető. Példa a telepítési terv ellenőrzésére:

```sh
sudo apt update
apt-cache policy butyokos-companion
apt-get --simulate install butyokos-companion
```

Az előző verziók elérhetőségét az aktuális csomagindexből ellenőrizd. Az aláírás vagy az index érvényességi hibája esetén várd meg a tároló javítását. Az APT hitelesítését hagyd bekapcsolva.

## Companion-frissítés régi DEV-beállítással

Ha a már engedélyezett DEV-forráson egy korábbi, 1-es prioritású szabály miatt
a Companion új verziója nem jelenik meg a Discoverben, telepítsd egyszer az
aláírt szabálycsomagot.

```sh
sudo apt update
sudo apt install butyokos-companion-dev-policy
```

A csomag csak a `butyokos-companion` számára ad 100-as prioritást ezen a DEV
forráson. A további Companion-frissítéseket a Discover vagy az APT a szokásos
módon ajánlja fel. A csomagforrások, a többi alkalmazás és a külön kernelcsatorna
prioritása megmarad.

## Bütyök Paint ikon

A Paint csomagban és a Discover ikonarchívumaiban szereplő cicás-ecsetes
ikon Debreceni Gergely BütyökOS-alkotása,
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) licenc alatt.
A Discover 64 és 128 pixeles PNG-je az eredeti SVG átméretezett változata.
A forrás és a licenc a Paint DEB dokumentációjában is megtalálható.

## English summary

This opt-in DEV archive supplies signed BütyökOS application packages for Kubuntu 26.04 on `amd64`. Use the source and verify the full signing-key fingerprint shown above. The package index and AppStream catalogue describe the currently published applications. Ubuntu/Kubuntu security updates continue to use their existing sources. Stable releases, kernel packages, and the admin-only Kanban follow separate channels.
