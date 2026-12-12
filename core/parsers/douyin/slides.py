from random import choice

from msgspec import Struct, field


class PlayAddr(Struct):
    url_list: list[str]


class Cover(Struct):
    url_list: list[str]


class Video(Struct):
    play_addr: PlayAddr
    cover: Cover
    duration: int


class Image(Struct):
    video: Video | None = None
    url_list: list[str] = field(default_factory=list)


class Avatar(Struct):
    url_list: list[str]


class Author(Struct):
    nickname: str
    # avatar_larger: Avatar
    avatar_thumb: Avatar


class Music(Struct):
    play_url: PlayAddr | None = None
    duration: int = 0


class SlidesData(Struct):
    author: Author
    desc: str
    create_time: int
    images: list[Image]
    music: Music | None = None

    @property
    def name(self) -> str:
        return self.author.nickname

    @property
    def music_url(self) -> str | None:
        """作品配乐地址，接口未返回时为空"""
        if self.music is None or self.music.play_url is None:
            return None
        return choice(self.music.play_url.url_list) if self.music.play_url.url_list else None

    @property
    def avatar_url(self) -> str:
        return choice(self.author.avatar_thumb.url_list)

    @property
    def image_urls(self) -> list[str]:
        return [choice(image.url_list) for image in self.images]

    @property
    def dynamic_urls(self) -> list[str]:
        return [choice(image.video.play_addr.url_list) for image in self.images if image.video]

    @property
    def media_items(self) -> list[tuple[str, str | None]]:
        """按发布顺序返回 (图片地址, 实况短片地址) 配对"""
        items: list[tuple[str, str | None]] = []
        for image in self.images:
            still = choice(image.url_list) if image.url_list else ""
            dynamic = (
                choice(image.video.play_addr.url_list) if image.video else None
            )
            items.append((still, dynamic))
        return items


class SlidesInfo(Struct):
    aweme_details: list[SlidesData] = field(default_factory=list)
